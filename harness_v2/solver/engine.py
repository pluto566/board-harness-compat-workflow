"""Tiered deterministic harness compatibility and repinning solver (L1/L2/L3)."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Sequence
from typing import Any, Protocol

from ..contracts import (
    ACTION_TIER_ADD_OR_PARK_WIRE,
    ACTION_TIER_REPIN_BOTH,
    ACTION_TIER_REPIN_SINGLE_END,
    ACTION_TIER_REUSE,
    ACTION_TIER_SELECT_STOCK,
    BoardConnectorV2,
    BoardPinV2,
    CandidateWiringV2,
    CompatibilityFinding,
    ConductorV2,
    ConnectorSpec,
    CostModel,
    DualCertificate,
    HarnessTopologyV2,
    HazardAssessment,
    MatrixCellV2,
    MoveOperation,
    SolveResultV2,
    SolveSolutionV2,
    TargetSpec,
    TerminalRef,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from ..io_utils import IssueV2
from .electrical import (
    _is_nc,
    _norm_protocol,
    _norm_role,
    check_cavity_mechanical,
    check_mechanical_mating,
    evaluate_assembly_rules,
    evaluate_board_pair_hazard,
    evaluate_wiring_hazards,
    pins_compatible,
)
from .flow import (
    MatchingResult,
    min_cost_bipartite_matching,
    min_cost_max_flow,
    murty_top_k_matching,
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


def _pin_matches_lock(pin: BoardPinV2, signals: tuple[str, ...], nets: tuple[str, ...]) -> bool:
    if nets and pin.net_name in nets:
        return True
    if signals and _pin_matches_signals(pin, frozenset(signals)):
        return True
    return False


def _connector_cavities(conn: BoardConnectorV2, catalog: dict[str, ConnectorSpec]) -> tuple[str, ...]:
    spec = catalog.get(conn.part_number)
    if spec is not None and spec.cavities:
        ids = [c.cavity_id for c in spec.cavities if not c.mechanical_only]
        for pin in conn.pins:
            if pin.cavity_id not in ids:
                ids.append(pin.cavity_id)
        return tuple(ids)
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
    h_cspec = host_spec.cavity_map().get(host_pin.cavity_id) if host_spec is not None else None
    h_elec = host_pin.electrical
    h_proto = h_elec.protocol.strip().upper()
    h_nc = h_proto == "NC" or h_elec.role.strip().lower() == "nc"
    for t_conn in target_conns:
        tp = t_conn.pin_by_cavity(target_cavity)
        if tp is None:
            if not h_nc:
                return False
            continue
        t_elec = tp.electrical
        t_proto = t_elec.protocol.strip().upper()
        t_nc = t_proto == "NC" or t_elec.role.strip().lower() == "nc"
        if h_nc != t_nc:
            return False
        if not h_nc:
            if h_elec.isolation_domain != t_elec.isolation_domain:
                return False
            shared_mux = h_elec.pinmux_group is not None and h_elec.pinmux_group == t_elec.pinmux_group
            if h_proto != t_proto and not shared_mux:
                return False
            if h_proto not in ("PWR", "GND", "SHIELD") and h_elec.bus_group != t_elec.bus_group and not shared_mux:
                return False
        t_spec = catalog.get(t_conn.part_number)
        t_cspec = t_spec.cavity_map().get(target_cavity) if t_spec is not None else None
        specs = tuple(s for s in (h_cspec, t_cspec) if s is not None)
        ok, _ = pins_compatible(host_pin, tp, conductor=conductor, cavity_specs=specs, board_id=t_conn.board_id)
        if not ok:
            return False
    return True


def _compute_end_locks(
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

    # Map current occupancy on end_id and host_end_id.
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

    # 1. Explicit physical & resolved visual locks.
    for cav in order.physical_locks_for_end(end_id):
        forbidden_dest.add(cav)
        for cond in occupant_on_end.get(cav, ()):
            locked_conds.add(cond.conductor_id)

    # 2. Empty-cavity locks (prevent insertion into locked empty cavities).
    for cav in order.empty_locks_for_end(end_id):
        forbidden_dest.add(cav)

    # 3. Signal / net locks.
    signal_locks = [lk for lk in order.locks if lk.kind == "signal"]
    if signal_locks:
        for cond in harness.conductors:
            hc = host_cav_of.get(cond.conductor_id)
            hp = host_conn.pin_by_cavity(hc) if hc is not None else None
            ec = end_cav_of.get(cond.conductor_id)
            matched = False
            for lk in signal_locks:
                if hp is not None and _pin_matches_lock(hp, lk.signals, lk.nets):
                    matched = True
                elif ec is not None and not is_host_end:
                    for tc in target_conns:
                        tp = tc.pin_by_cavity(ec)
                        if tp is not None and _pin_matches_lock(tp, lk.signals, lk.nets):
                            matched = True
                            break
                if matched:
                    break
            if matched:
                locked_conds.add(cond.conductor_id)
                if ec is not None:
                    forbidden_dest.add(ec)

    # 4. Protected signals policy (V1 exact default vs V2 allow_fix_miswired_protected).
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
                # Check against every target end's terminal on this conductor.
                t_terms = [t for t in cond.terminals if t.end_id != order.host_end_id and not t.parked]
                if not t_terms:
                    return False
                return all(
                    _compatible_across_targets(hp, target_conns, t.cavity_id, cond, host_spec, catalog)
                    for t in t_terms
                )
            return _compatible_across_targets(hp, target_conns, ec, cond, host_spec, catalog)

        # Protect wires carrying a protected signal on host.
        for cond in harness.conductors:
            hc = host_cav_of.get(cond.conductor_id)
            ec = end_cav_of.get(cond.conductor_id)
            hp = host_conn.pin_by_cavity(hc) if hc is not None else None
            if hp is not None and _pin_matches_signals(hp, order.protected_signals):
                if not order.allow_fix_miswired_protected or _is_cond_correctly_wired(cond):
                    locked_conds.add(cond.conductor_id)
                    if ec is not None:
                        forbidden_dest.add(ec)

        # Protect cavities carrying a protected signal on the relevant board side(s).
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
                else:
                    # Only protect cavities that are already correctly occupied (or empty & unused).
                    if occ and all(_is_cond_correctly_wired(c) for c in occ):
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
    old_map = stock.conductor_map()
    new_map = new_topology.conductor_map()

    raw_moves: list[tuple[str, str, str, str | None, str | None, int]] = []
    # Track displacement graphs per end: from_cav -> (cond_id, to_cav)
    per_end_disp: dict[str, dict[str, tuple[str, str | None]]] = defaultdict(dict)

    for cid in sorted(new_map):
        new_c = new_map[cid]
        if cid not in old_map:
            for t_idx, term in enumerate(new_c.terminals):
                term_cost = order.cost_model.add_wire_cost if t_idx == 0 else 0
                raw_moves.append((cid, term.end_id, "add", None, term.cavity_id, term_cost))
            continue
        old_c = old_map[cid]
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
                    per_end_disp[end_id][ot.cavity_id] = (cid, nt.cavity_id)

    # Decompose displacement graphs per end into chains (execute first) and permutation cycles.
    cycle_notes: dict[tuple[str, str], str] = {}
    cycle_complexity = 0
    step_priority: dict[tuple[str, str], int] = {}

    for end_id, disp in sorted(per_end_disp.items()):
        visited: set[str] = set()
        for start in sorted(disp):
            if start in visited:
                continue
            trail: list[str] = []
            trail_idx: dict[str, int] = {}
            cur: str | None = start
            while cur is not None and cur in disp and cur not in visited:
                if cur in trail_idx:
                    cyc = trail[trail_idx[cur]:]
                    cycle_complexity += 1
                    note = f"{len(cyc)}-cycle 互换（先退至暂存位再依次回插防错）"
                    for c_cav in cyc:
                        cid_here, _ = disp[c_cav]
                        cycle_notes[(cid_here, end_id)] = note
                        step_priority[(cid_here, end_id)] = 1
                    break
                trail_idx[cur] = len(trail)
                trail.append(cur)
                _, cur = disp[cur]
            visited.update(trail)
            for c_cav in trail:
                cid_here, _ = disp[c_cav]
                step_priority.setdefault((cid_here, end_id), 0)

    raw_moves.sort(key=lambda item: (step_priority.get((item[0], item[1]), 0), item[1], item[0]))
    moves: list[MoveOperation] = []
    total_cost = 0
    for step_idx, (cid, end_id, action, frm, to, cost) in enumerate(raw_moves, 1):
        note = cycle_notes.get((cid, end_id), "")
        moves.append(
            MoveOperation(
                conductor_id=cid,
                end_id=end_id,
                action=action,
                from_cavity=frm,
                to_cavity=to,
                cost=cost,
                step_order=step_idx,
                note=note,
            )
        )
        total_cost += cost

    return tuple(moves), cycle_complexity, total_cost


def _apply_single_end_assignment(
    stock: HarnessTopologyV2,
    end_id: str,
    cav_by_conductor: dict[str, str | None],
) -> HarnessTopologyV2:
    """Return a new HarnessTopologyV2 with `end_id` terminals updated per conductor."""
    new_conductors: list[ConductorV2] = []
    for cond in stock.conductors:
        if cond.conductor_id not in cav_by_conductor:
            new_conductors.append(cond)
            continue
        target_cav = cav_by_conductor[cond.conductor_id]
        new_terms: list[TerminalRef] = []
        for term in cond.terminals:
            if term.end_id == end_id:
                if target_cav is None:
                    new_terms.append(
                        TerminalRef(
                            end_id=term.end_id,
                            cavity_id=term.cavity_id,
                            connector_ref=term.connector_ref,
                            crimp_part=term.crimp_part,
                            parked=True,
                        )
                    )
                else:
                    new_terms.append(
                        TerminalRef(
                            end_id=term.end_id,
                            cavity_id=target_cav,
                            connector_ref=term.connector_ref,
                            crimp_part=term.crimp_part,
                            parked=False,
                        )
                    )
            else:
                new_terms.append(term)
        new_conductors.append(
            ConductorV2(
                conductor_id=cond.conductor_id,
                terminals=tuple(new_terms),
                awg=cond.awg,
                rated_current_ma=cond.rated_current_ma,
                length_mm=cond.length_mm,
                twisted_pair_group=cond.twisted_pair_group,
                shield_of=cond.shield_of,
                repin_cost_weight=cond.repin_cost_weight,
                wire_color=cond.wire_color,
                signal_hint=cond.signal_hint,
            )
        )
    return HarnessTopologyV2(
        harness_id=stock.harness_id,
        ends=stock.ends,
        conductors=tuple(new_conductors),
        source=stock.source,
        continuity_tier=stock.continuity_tier,
        stock_qty=stock.stock_qty,
        unit_cost_cents=stock.unit_cost_cents,
    )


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
    if len(moved_ends) <= 1:
        return ACTION_TIER_REPIN_SINGLE_END
    return ACTION_TIER_REPIN_BOTH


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


def _assembly_findings_for_targets(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    topology: HarnessTopologyV2,
    required_targets: Sequence[TargetSpec],
) -> tuple[CompatibilityFinding, ...]:
    catalog = workspace.connector_catalog_map()
    host_board = workspace.get_board(order.host_board_id)
    host_conn = host_board.get_connector(order.host_connector_ref)
    findings: list[CompatibilityFinding] = []
    # Group targets by compat_group (or evaluate each board if same end_id).
    by_end: dict[str, list[TargetSpec]] = defaultdict(list)
    for t in required_targets:
        by_end[t.end_id].append(t)

    if len(by_end) == 1:
        for t in required_targets:
            t_conn = workspace.get_board(t.board_id).get_connector(t.connector_ref)
            findings.extend(
                evaluate_assembly_rules(
                    host_connector=host_conn,
                    target_connectors={t.end_id: t_conn},
                    harness=topology,
                    host_end_id=order.host_end_id,
                    catalog=catalog,
                    board_id=t.board_id,
                )
            )
    else:
        # Multi-branch Y-harness: evaluate combined assembly across all branch ends simultaneously.
        # Pair each target on each branch end (product if multiple revisions on a branch).
        first_combo = {
            end_id: workspace.get_board(tlist[0].board_id).get_connector(tlist[0].connector_ref)
            for end_id, tlist in by_end.items()
        }
        findings.extend(
            evaluate_assembly_rules(
                host_connector=host_conn,
                target_connectors=first_combo,
                harness=topology,
                host_end_id=order.host_end_id,
                catalog=catalog,
            )
        )
        for end_id, tlist in by_end.items():
            for t in tlist[1:]:
                combo = dict(first_combo)
                combo[end_id] = workspace.get_board(t.board_id).get_connector(t.connector_ref)
                findings.extend(
                    evaluate_assembly_rules(
                        host_connector=host_conn,
                        target_connectors=combo,
                        harness=topology,
                        host_end_id=order.host_end_id,
                        catalog=catalog,
                        board_id=t.board_id,
                    )
                )
    return tuple(findings)


def _build_l1_bipartite(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    host_conn: BoardConnectorV2,
    target_conns: Sequence[BoardConnectorV2],
    movable_end: str,
    *,
    is_host_movable: bool,
    ignore_soft_policy: bool = False,
) -> tuple[
    list[ConductorV2],
    list[str],
    list[tuple[int, int, int]],
    dict[int, str | None],
]:
    """Build sparse bipartite matching instance for a single movable/fixed end."""
    catalog = workspace.connector_catalog_map()
    host_spec = catalog.get(host_conn.part_number)
    end_allowed = ignore_soft_policy or (movable_end in order.movable_ends)

    if ignore_soft_policy:
        locked_conds: set[str] = set()
        forbidden_dest: set[str] = set()
    else:
        locked_conds, forbidden_dest = _compute_end_locks(
            order,
            stock,
            host_conn,
            target_conns,
            movable_end,
            is_host_end=is_host_movable,
            catalog=catalog,
        )

    # Active conductors terminating on both host_end_id and target end.
    conductors = [
        c for c in stock.conductors
        if any(t.end_id == movable_end and not t.parked for t in c.terminals)
    ]

    if is_host_movable:
        right_cavs = list(_connector_cavities(host_conn, catalog))
    else:
        cav_sets = [_connector_cavities(tc, catalog) for tc in target_conns]
        common_cavs = set(cav_sets[0])
        for cs in cav_sets[1:]:
            common_cavs &= set(cs)
        right_cavs = [c for c in cav_sets[0] if c in common_cavs]

    right_idx_to_cav: dict[int, str | None] = {idx: cav for idx, cav in enumerate(right_cavs)}
    right_labels = [f"{movable_end}:{cav}" for cav in right_cavs]

    # Optional virtual park columns when allow_park_wire is enabled.
    park_offset = len(right_cavs)
    if order.allow_park_wire and end_allowed:
        for idx, cond in enumerate(conductors):
            right_idx_to_cav[park_offset + idx] = None
            right_labels.append(f"{movable_end}:PARK:{cond.conductor_id}")

    edges: list[tuple[int, int, int]] = []
    for u, cond in enumerate(conductors):
        orig_end_term = next(t for t in cond.terminals if t.end_id == movable_end and not t.parked)
        orig_cav = orig_end_term.cavity_id
        other_terms = [t for t in cond.terminals if t.end_id != movable_end and not t.parked]
        if not other_terms:
            continue
        other_cav = other_terms[0].cavity_id

        wire_locked = (not end_allowed) or (cond.conductor_id in locked_conds)
        unit_move_cost = move_cost_for_conductor(order.cost_model, cond, movable_end)

        for v, cand_cav in enumerate(right_cavs):
            if wire_locked and cand_cav != orig_cav:
                continue
            if cand_cav != orig_cav and cand_cav in forbidden_dest:
                continue

            if is_host_movable:
                hp = host_conn.pin_by_cavity(cand_cav)
                if hp is None:
                    continue
                if not _compatible_across_targets(hp, target_conns, other_cav, cond, host_spec, catalog):
                    continue
            else:
                hp = host_conn.pin_by_cavity(other_cav)
                if hp is None:
                    continue
                if not _compatible_across_targets(hp, target_conns, cand_cav, cond, host_spec, catalog):
                    continue

            cost = 0 if cand_cav == orig_cav else unit_move_cost
            edges.append((u, v, cost))

        if order.allow_park_wire and not wire_locked:
            # Allow parking only if conductor's fixed host pin is NC or spare (not active required signal).
            hp_fixed = host_conn.pin_by_cavity(other_cav) if not is_host_movable else None
            if hp_fixed is None or _is_nc(hp_fixed) or _norm_protocol(hp_fixed) in ("GND", "PWR", "SHIELD"):
                edges.append((u, park_offset + u, order.cost_model.park_wire_cost))

    return conductors, right_labels, edges, right_idx_to_cav


def _solve_l1_single_end(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    host_conn: BoardConnectorV2,
    target_conns: Sequence[BoardConnectorV2],
    required_targets: Sequence[TargetSpec],
    movable_end: str,
    *,
    is_host_movable: bool,
    is_primary_requested: bool,
) -> tuple[list[SolveSolutionV2], int, bool]:
    """Solve single-end (or fixed) problem via L1 sparse bipartite matching + Murty Top-K.

    Returns (solutions, alternative_optima_count, needs_escalation_to_l3).
    """
    conductors, right_labels, edges, right_idx_to_cav = _build_l1_bipartite(
        workspace,
        order,
        stock,
        host_conn,
        target_conns,
        movable_end,
        is_host_movable=is_host_movable,
    )
    num_l = len(conductors)
    num_r = len(right_labels)
    left_keys = tuple(f"{c.conductor_id}@{movable_end}" for c in conductors)
    right_keys = tuple(right_labels)

    # Cap Murty enumeration when connector is large to avoid factorial tie blowup (e.g. 16! GND ties).
    tie_probe_k = max(order.top_k, 16 if num_l <= 12 else order.top_k + 1)
    if order.top_k > 1 or num_l <= 8:
        matchings = murty_top_k_matching(num_l, num_r, edges, tie_probe_k)
    else:
        first = min_cost_bipartite_matching(num_l, num_r, edges, canonical_lex=True)
        matchings = [first] if first.feasible else []

    if not matchings:
        return [], 0, False

    opt_cost = matchings[0].total_cost
    assert opt_cost is not None
    alt_opt_count = sum(1 for m in matchings if m.total_cost == opt_cost)

    solutions: list[SolveSolutionV2] = []
    needs_escalation = False

    for m_res in matchings:
        assert m_res.assignment is not None and m_res.total_cost is not None
        cav_map = {
            conductors[u].conductor_id: right_idx_to_cav[v]
            for u, v in enumerate(m_res.assignment)
        }
        new_topo = _apply_single_end_assignment(stock, movable_end, cav_map)
        moves, cyc, total_cost = build_moves_and_cycles(stock, new_topo, order)

        if not _check_move_limits(order, moves):
            # If weights are non-uniform, a higher-cost fewer-moves solution might exist -> escalate!
            weights = {move_cost_for_conductor(order.cost_model, c, movable_end) for c in conductors}
            if len(weights) > 1:
                needs_escalation = True
            continue

        asm_findings = _assembly_findings_for_targets(workspace, order, new_topo, required_targets)
        if asm_findings:
            if any(f.code == "DIFF_PAIR_TWISTED_MISMATCH" for f in asm_findings):
                needs_escalation = True
            continue

        dual_cert: DualCertificate | None = None
        if m_res.dual_u is not None and m_res.dual_v is not None:
            dual_cert = DualCertificate(
                algorithm="sap_dijkstra_johnson",
                left_keys=left_keys,
                right_keys=right_keys,
                dual_u=m_res.dual_u,
                dual_v=m_res.dual_v,
                objective_value=m_res.total_cost,
                slack_verified=False,
            )

        moved_terminals = sum(1 for mv in moves if mv.action == "move")
        verdict = "REPIN" if (moved_terminals > 0 or any(mv.action != "move" for mv in moves)) else "PASS"
        tier = _action_tier_for_solution(stock, moves, is_primary_requested=is_primary_requested)
        cand = CandidateWiringV2(
            snapshot_id=workspace.snapshot_id,
            harness_id=stock.harness_id,
            topology=new_topo,
            moves=moves,
            source_order_id=order.order_id,
        )
        solutions.append(
            SolveSolutionV2(
                rank=len(solutions) + 1,
                harness_id=stock.harness_id,
                verdict=verdict,
                action_tier=tier,
                total_cost=total_cost,
                moved_terminals=moved_terminals,
                cycle_complexity=cyc,
                candidate=cand,
                moves=moves,
                dual_certificate=dual_cert,
                compatible_boards=tuple(t.board_id for t in required_targets),
            )
        )
        if len(solutions) >= order.top_k:
            break

    return solutions, alt_opt_count, (needs_escalation and not solutions)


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
                new_terms.append(
                    TerminalRef(
                        end_id=term.end_id,
                        cavity_id=term.cavity_id,
                        connector_ref=term.connector_ref,
                        crimp_part=term.crimp_part,
                        parked=(term.end_id == target_end),
                    )
                )
            elif term.end_id == host_end:
                new_terms.append(
                    TerminalRef(
                        end_id=term.end_id,
                        cavity_id=assigned[0],
                        connector_ref=term.connector_ref,
                        crimp_part=term.crimp_part,
                        parked=False,
                    )
                )
            elif term.end_id == target_end:
                new_terms.append(
                    TerminalRef(
                        end_id=term.end_id,
                        cavity_id=assigned[1],
                        connector_ref=term.connector_ref,
                        crimp_part=term.crimp_part,
                        parked=False,
                    )
                )
            else:
                new_terms.append(term)
        new_conductors.append(
            ConductorV2(
                conductor_id=cond.conductor_id,
                terminals=tuple(new_terms),
                awg=cond.awg,
                rated_current_ma=cond.rated_current_ma,
                length_mm=cond.length_mm,
                twisted_pair_group=cond.twisted_pair_group,
                shield_of=cond.shield_of,
                repin_cost_weight=cond.repin_cost_weight,
                wire_color=cond.wire_color,
                signal_hint=cond.signal_hint,
            )
        )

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

    return HarnessTopologyV2(
        harness_id=stock.harness_id,
        ends=stock.ends,
        conductors=tuple(new_conductors),
        source=stock.source,
        continuity_tier=stock.continuity_tier,
        stock_qty=stock.stock_qty,
        unit_cost_cents=stock.unit_cost_cents,
    )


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
    for a_grp, b_grp in blocks:
        # Exclude forbidden-empty cavities; when allow_add_wire=True, unoccupied protected cavities can accept added wires.
        occ_a = set(orig_a.values())
        occ_b = set(orig_b.values())
        eff_forb_a = add_forb_a if order.allow_add_wire else forbidden_a
        eff_forb_b = add_forb_b if order.allow_add_wire else forbidden_b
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
                per_wire_ma = default_wire_ma
                if a_grp[0] in host_cav_specs:
                    per_wire_ma = min(per_wire_ma, host_cav_specs[a_grp[0]].rated_current_ma)
                for tmap in target_cav_specs_list:
                    if b_grp[0] in tmap:
                        per_wire_ma = min(per_wire_ma, tmap[b_grp[0]].rated_current_ma)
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
            a_set = set(a_grp)
            b_set = set(b_grp)
            in_a = a0 in a_set
            in_b = b0 in b_set
            if lock_a_w and not in_a:
                continue
            if lock_b_w and not in_b:
                continue
            # Ensure wire can legally move into at least one non-forbidden cavity if moving.
            if not in_a and not any(a not in forbidden_a for a in a_grp):
                continue
            if not in_b and not any(b not in forbidden_b for b in b_grp):
                continue
            # Check AWG compatibility on representative cavity.
            if a_grp[0] in host_cav_specs and check_cavity_mechanical(cond, host_cav_specs[a_grp[0]]):
                continue
            if any(b_grp[0] in tmap and check_cavity_mechanical(cond, tmap[b_grp[0]]) for tmap in target_cav_specs_list):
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

        a_set = set(a_grp)
        b_set = set(b_grp)
        chosen_a: dict[str, str] = {}
        chosen_b: dict[str, str] = {}
        used_a: set[str] = set()
        used_b: set[str] = set()

        # First keep all conductors already sitting inside a_grp / b_grp at zero cost!
        for c in assigned_conds:
            a0 = orig_a[c.conductor_id]
            if a0 in a_set and a0 not in used_a:
                chosen_a[c.conductor_id] = a0
                used_a.add(a0)
            b0 = orig_b[c.conductor_id]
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

    moved_terminals = sum(1 for mv in moves if mv.action == "move")
    verdict = "REPIN" if (moved_terminals > 0 or any(mv.action != "move" for mv in moves)) else "PASS"
    tier = _action_tier_for_solution(stock, moves, is_primary_requested=is_primary_requested)
    cand = CandidateWiringV2(
        snapshot_id=workspace.snapshot_id,
        harness_id=stock.harness_id,
        topology=new_topo,
        moves=moves,
        source_order_id=order.order_id,
    )
    sol = SolveSolutionV2(
        rank=1,
        harness_id=stock.harness_id,
        verdict=verdict,
        action_tier=tier,
        total_cost=total_cost,
        moved_terminals=moved_terminals,
        cycle_complexity=cyc,
        candidate=cand,
        moves=moves,
        dual_certificate=None,
        compatible_boards=tuple(t.board_id for t in required_targets),
    )
    return [sol], False


def _solve_l3_y_branch(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    host_conn: BoardConnectorV2,
    required_targets: Sequence[TargetSpec],
    *,
    is_primary_requested: bool,
) -> list[SolveSolutionV2]:
    """Solve multi-end / Y-branch harness by per-end exact L1 matching + joint verification."""
    catalog = workspace.connector_catalog_map()
    by_end: dict[str, list[TargetSpec]] = defaultdict(list)
    for t in required_targets:
        by_end[t.end_id].append(t)

    # Check mechanical mating for host and every branch end.
    ends_map = stock.end_map()
    if order.host_end_id not in ends_map:
        return []
    if check_mechanical_mating(ends_map[order.host_end_id], host_conn, catalog):
        return []
    for end_id, tspecs in by_end.items():
        if end_id not in ends_map:
            return []
        for ts in tspecs:
            tc = workspace.get_board(ts.board_id).get_connector(ts.connector_ref)
            if check_mechanical_mating(ends_map[end_id], tc, catalog):
                return []

    current_topo = stock
    for end_id in sorted(by_end):
        t_conns = [workspace.get_board(ts.board_id).get_connector(ts.connector_ref) for ts in by_end[end_id]]
        conductors, right_labels, edges, right_idx_to_cav = _build_l1_bipartite(
            workspace,
            order,
            current_topo,
            host_conn,
            t_conns,
            end_id,
            is_host_movable=False,
        )
        m_res = min_cost_bipartite_matching(len(conductors), len(right_labels), edges, canonical_lex=True)
        if not m_res.feasible or m_res.assignment is None:
            return []
        cav_map = {conductors[u].conductor_id: right_idx_to_cav[v] for u, v in enumerate(m_res.assignment)}
        current_topo = _apply_single_end_assignment(current_topo, end_id, cav_map)

    moves, cyc, total_cost = build_moves_and_cycles(stock, current_topo, order)
    if not _check_move_limits(order, moves):
        return []
    if _assembly_findings_for_targets(workspace, order, current_topo, required_targets):
        return []

    moved_terminals = sum(1 for mv in moves if mv.action == "move")
    verdict = "REPIN" if (moved_terminals > 0 or any(mv.action != "move" for mv in moves)) else "PASS"
    tier = _action_tier_for_solution(stock, moves, is_primary_requested=is_primary_requested)
    cand = CandidateWiringV2(
        snapshot_id=workspace.snapshot_id,
        harness_id=stock.harness_id,
        topology=current_topo,
        moves=moves,
        source_order_id=order.order_id,
    )
    return [
        SolveSolutionV2(
            rank=1,
            harness_id=stock.harness_id,
            verdict=verdict,
            action_tier=tier,
            total_cost=total_cost,
            moved_terminals=moved_terminals,
            cycle_complexity=cyc,
            candidate=cand,
            moves=moves,
            dual_certificate=None,
            compatible_boards=tuple(t.board_id for t in required_targets),
        )
    ]


def _solve_l3_constrained_bnb(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    host_conn: BoardConnectorV2,
    target_conns: Sequence[BoardConnectorV2],
    required_targets: Sequence[TargetSpec],
    target_end: str,
    *,
    is_primary_requested: bool,
) -> list[SolveSolutionV2]:
    """Exact Branch-and-Bound for twisted-pair coupling, dual-end non-block, and dual budgets."""
    catalog = workspace.connector_catalog_map()
    host_end = order.host_end_id
    move_a = host_end in order.movable_ends
    move_b = target_end in order.movable_ends
    host_spec = catalog.get(host_conn.part_number)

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
    all_a = _connector_cavities(host_conn, catalog)
    cav_sets_b = [_connector_cavities(tc, catalog) for tc in target_conns]
    common_b = set(cav_sets_b[0])
    for cs in cav_sets_b[1:]:
        common_b &= set(cs)
    all_b = tuple(c for c in cav_sets_b[0] if c in common_b)

    # Precompute legal (a_cav, b_cav, cost, move_a_flag, move_b_flag) per conductor.
    domains: list[list[tuple[str, str, int, int, int]]] = []
    for cond in conductors:
        a0 = next(t.cavity_id for t in cond.terminals if t.end_id == host_end and not t.parked)
        b0 = next(t.cavity_id for t in cond.terminals if t.end_id == target_end and not t.parked)
        lock_a_w = (not move_a) or (cond.conductor_id in locked_a)
        lock_b_w = (not move_b) or (cond.conductor_id in locked_b)
        ca = move_cost_for_conductor(order.cost_model, cond, host_end)
        cb = move_cost_for_conductor(order.cost_model, cond, target_end)

        cand_a = (a0,) if lock_a_w else tuple(a for a in all_a if a == a0 or a not in forbidden_a)
        cand_b = (b0,) if lock_b_w else tuple(b for b in all_b if b == b0 or b not in forbidden_b)
        opts: list[tuple[str, str, int, int, int]] = []
        for a in cand_a:
            hp = host_conn.pin_by_cavity(a)
            if hp is None:
                continue
            for b in cand_b:
                if _compatible_across_targets(hp, target_conns, b, cond, host_spec, catalog):
                    ma = 0 if a == a0 else 1
                    mb = 0 if b == b0 else 1
                    opts.append((a, b, ma * ca + mb * cb, ma, mb))
        if not opts:
            return []
        opts.sort(key=lambda x: (x[2], x[3] + x[4], x[0], x[1]))
        domains.append(opts)

    # Order conductors by MRV (smallest domain first) for rapid pruning.
    order_idx = sorted(range(len(conductors)), key=lambda idx: (len(domains[idx]), conductors[idx].conductor_id))
    ordered_conds = [conductors[i] for i in order_idx]
    ordered_domains = [domains[i] for i in order_idx]
    n = len(ordered_conds)

    # Admissible suffix lower bounds on cost and moves.
    min_cost_suffix = [0] * (n + 1)
    min_move_suffix = [0] * (n + 1)
    for i in range(n - 1, -1, -1):
        min_cost_suffix[i] = min_cost_suffix[i + 1] + min(o[2] for o in ordered_domains[i])
        min_move_suffix[i] = min_move_suffix[i + 1] + min(o[3] + o[4] for o in ordered_domains[i])

    max_total_moves = order.max_moved
    max_a_moves = order.max_moved_for_end(host_end)
    max_b_moves = order.max_moved_for_end(target_end)

    best_key: tuple[int, int] | None = None
    best_assign: dict[str, tuple[str, str]] | None = None
    used_a: set[str] = set()
    used_b: set[str] = set()
    chosen: dict[str, tuple[str, str]] = {}
    node_budget = [50000]

    def _dfs(pos: int, cur_cost: int, cur_ma: int, cur_mb: int) -> None:
        nonlocal best_key, best_assign
        if node_budget[0] <= 0:
            return
        node_budget[0] -= 1

        cur_moves = cur_ma + cur_mb
        if max_total_moves is not None and cur_moves + min_move_suffix[pos] > max_total_moves:
            return
        if max_a_moves is not None and cur_ma > max_a_moves:
            return
        if max_b_moves is not None and cur_mb > max_b_moves:
            return
        if best_key is not None and (cur_cost + min_cost_suffix[pos]) > best_key[0]:
            return

        if pos == n:
            key = (cur_cost, cur_moves)
            if best_key is not None and key >= best_key:
                return
            topo = _apply_dual_end_assignment(
                stock, host_end, target_end, order.host_connector_ref, required_targets[0].connector_ref,
                dict(chosen), [],
            )
            if _assembly_findings_for_targets(workspace, order, topo, required_targets):
                return
            best_key = key
            best_assign = dict(chosen)
            return

        cond = ordered_conds[pos]
        for a, b, cost, ma, mb in ordered_domains[pos]:
            if a in used_a or b in used_b:
                continue
            used_a.add(a)
            used_b.add(b)
            chosen[cond.conductor_id] = (a, b)
            _dfs(pos + 1, cur_cost + cost, cur_ma + ma, cur_mb + mb)
            del chosen[cond.conductor_id]
            used_a.remove(a)
            used_b.remove(b)

    _dfs(0, 0, 0, 0)
    if best_assign is None:
        return []

    new_topo = _apply_dual_end_assignment(
        stock, host_end, target_end, order.host_connector_ref, required_targets[0].connector_ref, best_assign, []
    )
    moves, cyc, total_cost = build_moves_and_cycles(stock, new_topo, order)
    moved_terminals = sum(1 for mv in moves if mv.action == "move")
    verdict = "REPIN" if (moved_terminals > 0 or any(mv.action != "move" for mv in moves)) else "PASS"
    tier = _action_tier_for_solution(stock, moves, is_primary_requested=is_primary_requested)
    cand = CandidateWiringV2(
        snapshot_id=workspace.snapshot_id,
        harness_id=stock.harness_id,
        topology=new_topo,
        moves=moves,
        source_order_id=order.order_id,
    )
    return [
        SolveSolutionV2(
            rank=1,
            harness_id=stock.harness_id,
            verdict=verdict,
            action_tier=tier,
            total_cost=total_cost,
            moved_terminals=moved_terminals,
            cycle_complexity=cyc,
            candidate=cand,
            moves=moves,
            dual_certificate=None,
            compatible_boards=tuple(t.board_id for t in required_targets),
        )
    ]


def _validate_order_inputs(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
) -> tuple[list[IssueV2], list[HarnessTopologyV2], list[TargetSpec]]:
    issues: list[IssueV2] = []
    board_map = workspace.board_map()
    inv_map = workspace.inventory_map()

    if order.host_board_id not in board_map:
        issues.append(IssueV2("UNKNOWN_BOARD", f"{order.source}#host_board_id", f"工作区不存在主板 {order.host_board_id!r}"))
    else:
        host_b = board_map[order.host_board_id]
        if order.host_connector_ref not in host_b.connector_map():
            issues.append(
                IssueV2(
                    "UNKNOWN_CONNECTOR",
                    f"{order.source}#host_connector_ref",
                    f"主板 {order.host_board_id} 不存在连接器 {order.host_connector_ref!r}",
                )
            )

    required_targets = [t for t in order.targets if t.requirement == "required"]
    if not required_targets:
        issues.append(IssueV2("TARGET_BOARDS", f"{order.source}#targets", "需要至少一个 required 目标板卡"))
    for idx, t in enumerate(order.targets):
        if t.board_id not in board_map:
            issues.append(IssueV2("TARGET_BOARDS", f"{order.source}#targets[{idx}]", f"未知目标板卡 {t.board_id!r}"))
        elif t.connector_ref not in board_map[t.board_id].connector_map():
            issues.append(
                IssueV2(
                    "UNKNOWN_CONNECTOR",
                    f"{order.source}#targets[{idx}].connector_ref",
                    f"板卡 {t.board_id} 不存在连接器 {t.connector_ref!r}",
                )
            )

    for idx, lk in enumerate(order.locks):
        if lk.kind == "visual" and not lk.resolved_cavity:
            issues.append(
                IssueV2(
                    "VIEW_UNRESOLVED",
                    f"{order.source}#locks[{idx}]",
                    "视觉锁孔尚未解析为确定物理孔号，请先完成视角/方向确认",
                )
            )

    harnesses: list[HarnessTopologyV2] = []
    if order.candidate_harnesses:
        for hid in order.candidate_harnesses:
            if hid not in inv_map:
                issues.append(IssueV2("UNKNOWN_INVENTORY", f"{order.source}#candidate_harnesses", f"未知库存线束 {hid!r}"))
            else:
                harnesses.append(inv_map[hid])
    else:
        if order.inventory_mode == "specific":
            issues.append(IssueV2("UNKNOWN_INVENTORY", f"{order.source}#candidate_harnesses", "specific 模式需指定库存线束编号"))
        else:
            harnesses = list(workspace.inventory)
            if not harnesses:
                issues.append(IssueV2("UNKNOWN_INVENTORY", f"{order.source}#inventory", "工作区没有可用库存线束"))

    return issues, harnesses, required_targets


def _solution_sort_key(sol: SolveSolutionV2, objective: str) -> tuple[Any, ...]:
    assign_key = tuple(
        (c.conductor_id, tuple((t.end_id, t.cavity_id, t.parked) for t in c.terminals))
        for c in sol.candidate.topology.conductors
    )
    if objective == "min_cost":
        return (0 if sol.moved_terminals == 0 and sol.action_tier <= ACTION_TIER_SELECT_STOCK else 1,
                sol.total_cost, sol.moved_terminals, sol.cycle_complexity, sol.harness_id, assign_key)
    if objective == "prefer_reuse":
        return (sol.action_tier, sol.total_cost, sol.moved_terminals, sol.cycle_complexity, sol.harness_id, assign_key)
    # min_moves / min_risk default
    return (0 if sol.moved_terminals == 0 else 1, sol.moved_terminals, sol.action_tier,
            sol.total_cost, sol.cycle_complexity, sol.harness_id, assign_key)


def _build_order_matrix(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    after_topo: HarnessTopologyV2 | None,
    primary_sol: SolveSolutionV2 | None,
) -> tuple[MatrixCellV2, ...]:
    req_ids = {t.board_id for t in order.targets if t.requirement == "required"}
    target_end_by_board = {t.board_id: (t.connector_ref, t.end_id) for t in order.targets}
    default_end = order.targets[0].end_id if order.targets else "B"
    default_conn = order.targets[0].connector_ref if order.targets else "J1"

    cells: list[MatrixCellV2] = []
    for board in workspace.boards:
        if board.board_id == order.host_board_id:
            continue
        conn_ref, end_id = target_end_by_board.get(board.board_id, (default_conn, default_end))
        if conn_ref not in board.connector_map() or end_id not in stock.end_map():
            continue
        before_h = evaluate_board_pair_hazard(
            workspace, order.host_board_id, board.board_id, stock,
            host_connector_ref=order.host_connector_ref, target_connector_ref=conn_ref,
            host_end_id=order.host_end_id, target_end_id=end_id, state="before",
        )
        after_h: HazardAssessment | None = None
        after_compat: bool | None = None
        if after_topo is not None:
            after_h = evaluate_board_pair_hazard(
                workspace, order.host_board_id, board.board_id, after_topo,
                host_connector_ref=order.host_connector_ref, target_connector_ref=conn_ref,
                host_end_id=order.host_end_id, target_end_id=end_id, state="after",
            )
            after_compat = after_h.compatible
        regression = bool(before_h.compatible and after_compat is False and board.board_id not in req_ids)
        cells.append(
            MatrixCellV2(
                host_board_id=order.host_board_id,
                target_board_id=board.board_id,
                harness_id=stock.harness_id,
                required=board.board_id in req_ids,
                before_compatible=before_h.compatible,
                after_compatible=after_compat,
                verdict=primary_sol.verdict if primary_sol is not None else "UNSAT",
                moved_terminals=primary_sol.moved_terminals if primary_sol is not None else None,
                total_cost=primary_sol.total_cost if primary_sol is not None else None,
                before_hazard=before_h,
                after_hazard=after_h,
                regression_risk=regression,
            )
        )
    return tuple(cells)


class StdlibExactBackend:
    """Zero-dependency pure-Python exact tiered solver (L1/L2/L3)."""

    name = "stdlib_exact"

    def solve(self, workspace: WorkspaceEvidenceV2, order: WorkOrderV2) -> SolveResultV2:
        from .diagnostics import diagnose_unsat

        issues, harnesses, required_targets = _validate_order_inputs(workspace, order)
        if issues:
            return SolveResultV2(
                verdict="NEEDS_CONFIRMATION",
                snapshot_id=workspace.snapshot_id,
                order_id=order.order_id,
                solver_backend=self.name,
                solver_level="L1",
                issues=tuple(issues),
                reason="; ".join(f"{i.source}: {i.detail}" for i in issues),
            )

        catalog = workspace.connector_catalog_map()
        host_conn = workspace.get_board(order.host_board_id).get_connector(order.host_connector_ref)
        target_ends = sorted({t.end_id for t in required_targets})
        primary_requested_id = order.candidate_harnesses[0] if order.candidate_harnesses else None

        all_solutions: list[SolveSolutionV2] = []
        used_level = "L1"
        total_alt_opt = 0
        mechanical_failures: list[CompatibilityFinding] = []

        for stock in harnesses:
            is_primary = (primary_requested_id is None) or (stock.harness_id == primary_requested_id)
            ends_map = stock.end_map()

            # Check Y-branch / multi-end topology (L3).
            is_y_branch = len(target_ends) > 1 or len(stock.ends) > 2 or any(c.is_branch for c in stock.conductors)
            if is_y_branch:
                used_level = "L3"
                sols = _solve_l3_y_branch(
                    workspace, order, stock, host_conn, required_targets, is_primary_requested=is_primary
                )
                all_solutions.extend(sols)
                continue

            target_end = target_ends[0]
            if order.host_end_id not in ends_map or target_end not in ends_map:
                continue
            target_conns = [workspace.get_board(t.board_id).get_connector(t.connector_ref) for t in required_targets]
            mech = list(check_mechanical_mating(ends_map[order.host_end_id], host_conn, catalog))
            for tc in target_conns:
                mech.extend(check_mechanical_mating(ends_map[target_end], tc, catalog))
            if mech:
                mechanical_failures.extend(mech)
                continue

            both_movable = (order.host_end_id in order.movable_ends) and (target_end in order.movable_ends)
            if both_movable or order.allow_add_wire:
                if used_level == "L1":
                    used_level = "L2"
                sols, escalate = _solve_l2_dual_or_flow(
                    workspace, order, stock, host_conn, target_conns, required_targets, target_end,
                    is_primary_requested=is_primary,
                )
                if sols:
                    all_solutions.extend(sols)
                elif escalate:
                    used_level = "L3"
                    all_solutions.extend(
                        _solve_l3_constrained_bnb(
                            workspace, order, stock, host_conn, target_conns, required_targets, target_end,
                            is_primary_requested=is_primary,
                        )
                    )
            else:
                only_host_movable = (order.host_end_id in order.movable_ends) and (target_end not in order.movable_ends)
                movable_end = order.host_end_id if only_host_movable else target_end
                sols, alt_opt, escalate = _solve_l1_single_end(
                    workspace, order, stock, host_conn, target_conns, required_targets, movable_end,
                    is_host_movable=only_host_movable, is_primary_requested=is_primary,
                )
                if sols:
                    all_solutions.extend(sols)
                    total_alt_opt = max(total_alt_opt, alt_opt)
                elif escalate:
                    used_level = "L3"
                    all_solutions.extend(
                        _solve_l3_constrained_bnb(
                            workspace, order, stock, host_conn, target_conns, required_targets, target_end,
                            is_primary_requested=is_primary,
                        )
                    )

        primary_stock = harnesses[0]
        before_hazards = evaluate_wiring_hazards(workspace, order, primary_stock, state="before")

        if all_solutions:
            all_solutions.sort(key=lambda s: _solution_sort_key(s, order.cost_model.objective))
            # Deduplicate identical topologies while preserving rank order.
            ranked: list[SolveSolutionV2] = []
            seen_sig: set[tuple[str, Any]] = set()
            for sol in all_solutions:
                sig = (
                    sol.harness_id,
                    tuple((c.conductor_id, tuple((t.end_id, t.cavity_id, t.parked) for t in c.terminals))
                          for c in sol.candidate.topology.conductors),
                )
                if sig in seen_sig:
                    continue
                seen_sig.add(sig)
                ranked.append(
                    SolveSolutionV2(
                        rank=len(ranked) + 1,
                        harness_id=sol.harness_id,
                        verdict=sol.verdict,
                        action_tier=sol.action_tier,
                        total_cost=sol.total_cost,
                        moved_terminals=sol.moved_terminals,
                        cycle_complexity=sol.cycle_complexity,
                        candidate=sol.candidate,
                        moves=sol.moves,
                        dual_certificate=sol.dual_certificate,
                        compatible_boards=sol.compatible_boards,
                        incompatible_boards=sol.incompatible_boards,
                    )
                )
                if len(ranked) >= order.top_k:
                    break

            best = ranked[0]
            chosen_stock = workspace.get_harness(best.harness_id)
            before_hazards = evaluate_wiring_hazards(workspace, order, chosen_stock, state="before")
            after_hazards = evaluate_wiring_hazards(workspace, order, best.candidate.topology, state="after")
            matrix = _build_order_matrix(workspace, order, chosen_stock, best.candidate.topology, best)
            compat_ids = tuple(c.target_board_id for c in matrix if c.after_compatible)
            incompat_ids = tuple(c.target_board_id for c in matrix if c.after_compatible is False)
            ranked[0] = SolveSolutionV2(
                rank=best.rank,
                harness_id=best.harness_id,
                verdict=best.verdict,
                action_tier=best.action_tier,
                total_cost=best.total_cost,
                moved_terminals=best.moved_terminals,
                cycle_complexity=best.cycle_complexity,
                candidate=best.candidate,
                moves=best.moves,
                dual_certificate=best.dual_certificate,
                compatible_boards=compat_ids,
                incompatible_boards=incompat_ids,
            )
            opt_cnt = max(total_alt_opt, sum(1 for s in all_solutions if s.total_cost == best.total_cost and s.moved_terminals == best.moved_terminals))
            return SolveResultV2(
                verdict=best.verdict,
                snapshot_id=workspace.snapshot_id,
                order_id=order.order_id,
                solver_backend=self.name,
                solver_level=used_level,
                solutions=tuple(ranked),
                before_hazards=before_hazards,
                after_hazards=after_hazards,
                matrix=matrix,
                alternative_optima_count=opt_cnt,
            )

        # UNSAT: produce structured MUS / Hall witness / ranked MCS diagnostics.
        unsat_cert = diagnose_unsat(
            workspace, order, harnesses, required_targets, mechanical_findings=tuple(mechanical_failures)
        )
        matrix = _build_order_matrix(workspace, order, primary_stock, None, None)
        return SolveResultV2(
            verdict="UNSAT",
            snapshot_id=workspace.snapshot_id,
            order_id=order.order_id,
            solver_backend=self.name,
            solver_level=used_level,
            solutions=(),
            unsat_certificate=unsat_cert,
            before_hazards=before_hazards,
            after_hazards=(),
            matrix=matrix,
            reason=unsat_cert.reason,
        )


register_backend(StdlibExactBackend())


def solve_v2(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    *,
    backend: str = "stdlib_exact",
) -> SolveResultV2:
    """Run the deterministic V2 solver on a verified workspace and work order."""
    return get_backend(backend).solve(workspace, order)
