"""L1 exact sparse bipartite matching and Murty Top-K solver for single-end repinning."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence

from ..contracts import (
    BoardConnectorV2,
    ConductorV2,
    ConnectorSpec,
    DualCertificate,
    HarnessTopologyV2,
    SolveSolutionV2,
    TargetSpec,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from .cavity_span import cavity_within_span, effective_cavity_span_limit
from .common import (
    _apply_single_end_assignment,
    _assembly_findings_for_targets,
    _cavity_max_crimps_multi,
    _cavity_max_crimps_single,
    _check_move_limits,
    _compatible_across_targets,
    _compute_end_locks,
    _connector_cavities,
    _make_solution,
    build_moves_and_cycles,
    move_cost_for_conductor,
)
from .escalation import BULK_REDLINE_FINDING_CODES
from .flow import min_cost_bipartite_matching, murty_top_k_matching
from .mechanical import check_cavity_mechanical


def _spare_fits(cond: ConductorV2, cavity: str, specs: Sequence[ConnectorSpec | None]) -> bool:
    """A one-ended wire has no signal pair, but must fit every mating connector."""
    awg = cond.awg
    for spec in specs:
        if spec and spec.cavities:
            slot = spec.cavity_by_id(cavity)
            if (
                slot is None
                or slot.mechanical_only
                or slot.max_crimps < 1
                or (slot.min_awg <= slot.max_awg and not (slot.min_awg <= awg <= slot.max_awg))
            ):
                return False
    return True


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
    _compat_cache: dict[tuple[str, str, int], bool] | None = None,
) -> tuple[
    list[ConductorV2],
    list[str],
    list[tuple[int, int, int]],
    dict[int, str | None],
]:
    """Build sparse bipartite matching instance for a single movable/fixed end."""
    catalog = workspace._catalog_index  # type: ignore[attr-defined]
    host_spec = catalog.get(host_conn.part_number)
    target_specs = tuple(catalog.get(tc.part_number) for tc in target_conns)
    end_allowed = ignore_soft_policy or (movable_end in order.movable_ends)

    if ignore_soft_policy:
        locked_conds: set[str] = set()
        forbidden_dest: set[str] = set()
    else:
        locked_conds, forbidden_dest = _compute_end_locks(
            workspace, order,
            stock,
            host_conn,
            target_conns,
            movable_end,
            is_host_end=is_host_movable,
            catalog=catalog,
        )

    # Include one-ended spares: they still occupy a physical cavity.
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
    park_enabled = order.allow_park_wire and end_allowed
    park_offset = len(right_cavs)
    if park_enabled:
        for idx, cond in enumerate(conductors):
            right_idx_to_cav[park_offset + idx] = None
            right_labels.append(f"{movable_end}:PARK:{cond.conductor_id}")
    # Lexicographic min_moves weights: one extra repinned terminal must always dominate
    # every possible weighted cost, so BIG is strictly larger than the worst feasible sum.
    big = 0
    if order.cost_model.objective == "min_moves":
        big = 1 + sum(
            max(
                move_cost_for_conductor(order.cost_model, cond, movable_end),
                order.cost_model.park_wire_cost if park_enabled else 0,
            )
            for cond in conductors
        )

    # `ignore_soft_policy` probes hard physical feasibility only: order locks
    # (including empty locks) are deliberately stripped for that stage.
    empty_locks = frozenset() if ignore_soft_policy else order.empty_locks_for_end(movable_end)
    edges: list[tuple[int, int, int]] = []
    compat_cache: dict[tuple[str, str, int], bool] = _compat_cache if _compat_cache is not None else {}
    span_specs = (host_spec,) if is_host_movable else target_specs
    host_pin_by_cav = host_conn.pin_by_cavity

    for u, cond in enumerate(conductors):
        orig_end_term = next(t for t in cond.terminals if t.end_id == movable_end and not t.parked)
        orig_cav = orig_end_term.cavity_id
        other_cav = next((
            t.cavity_id for t in cond.terminals if not t.parked
            and (t.end_id != movable_end if is_host_movable else t.end_id == order.host_end_id)
        ), None)
        if other_cav is None and not cond.is_floating:
            continue

        wire_locked = (not end_allowed) or (cond.conductor_id in locked_conds)
        eff_limit = None if ignore_soft_policy else effective_cavity_span_limit(cond, order)
        unit_move_cost = move_cost_for_conductor(order.cost_model, cond, movable_end)
        fixed_hp = host_pin_by_cav(other_cav) if (other_cav is not None and not is_host_movable) else None
        awg = cond.awg

        for v, cand_cav in enumerate(right_cavs):
            if wire_locked and cand_cav != orig_cav:
                continue
            # An empty lock requires the cavity to be vacant in the final topology:
            # even the original occupant must move out or be parked elsewhere.
            if cand_cav in empty_locks:
                continue
            if cand_cav != orig_cav and cand_cav in forbidden_dest:
                continue
            if eff_limit is not None and cand_cav != orig_cav and not cavity_within_span(
                orig_cav, cand_cav, span_specs, right_cavs, eff_limit
            ):
                continue

            if other_cav is None:
                if not _spare_fits(cond, cand_cav, span_specs):
                    continue
            elif is_host_movable:
                ck = (cand_cav, other_cav, awg)
                ok = compat_cache.get(ck)
                if ok is None:
                    hp = host_pin_by_cav(cand_cav)
                    ok = hp is not None and _compatible_across_targets(
                        hp, target_conns, other_cav, cond, host_spec, catalog
                    )
                    compat_cache[ck] = ok
                if not ok:
                    continue
            else:
                if fixed_hp is None:
                    continue
                ck = (other_cav, cand_cav, awg)
                ok = compat_cache.get(ck)
                if ok is None:
                    ok = _compatible_across_targets(
                        fixed_hp, target_conns, cand_cav, cond, host_spec, catalog
                    )
                    compat_cache[ck] = ok
                if not ok:
                    continue

            cost = 0 if cand_cav == orig_cav else big + unit_move_cost
            edges.append((u, v, cost))

        if park_enabled and not wire_locked:
            # Any unlocked wire may park; downstream assembly and recheck guards reject
            # parking that unwires a required or protected signal.
            edges.append((u, park_offset + u, big + order.cost_model.park_wire_cost))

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
    _compat_cache: dict[tuple[str, str, int], bool] | None = None,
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
        _compat_cache=_compat_cache,
    )
    catalog = workspace._catalog_index  # type: ignore[attr-defined]
    occ_on_movable: dict[str, int] = defaultdict(int)
    for cond in conductors:
        for term in cond.terminals:
            if term.end_id == movable_end and not term.parked:
                occ_on_movable[term.cavity_id] += 1
    if is_host_movable:
        h_spec = catalog.get(host_conn.part_number)
        h_cmaps = h_spec.cavity_map() if h_spec is not None else {}
        has_multi_crimp_cap = any(
            _cavity_max_crimps_single(c, h_cmaps) > 1 for c in _connector_cavities(host_conn, catalog)
        )
    else:
        t_cmaps = [
            (catalog[tc.part_number].cavity_map() if tc.part_number in catalog else {})
            for tc in target_conns
        ]
        cavs_t = set(right_idx_to_cav.values()) - {None}
        has_multi_crimp_cap = any(
            _cavity_max_crimps_multi(c, t_cmaps) > 1 for c in cavs_t if c is not None
        )
    if any(cnt > 1 for cnt in occ_on_movable.values()):
        return [], 0, True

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
        return [], 0, has_multi_crimp_cap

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
            if len(weights) > 1 or order.allow_park_wire:
                needs_escalation = True
            continue

        asm_findings = _assembly_findings_for_targets(workspace, order, new_topo, required_targets)
        if asm_findings:
            # A rejected prefix of relaxed assignments cannot prove infeasibility.
            truncated = len(matchings) == tie_probe_k or (order.top_k == 1 and num_l > 8)
            if truncated or any(f.code in BULK_REDLINE_FINDING_CODES for f in asm_findings):
                needs_escalation = True
            continue

        # A costlier assignment after filtering cannot use the relaxed matching dual.
        if not solutions and m_res.total_cost != opt_cost:
            return [], 0, True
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

        solutions.append(
            _make_solution(
                workspace=workspace,
                order=order,
                stock=stock,
                new_topo=new_topo,
                moves=moves,
                cycle_complexity=cyc,
                total_cost=total_cost,
                required_targets=required_targets,
                is_primary_requested=is_primary_requested,
                rank=len(solutions) + 1,
                dual_certificate=dual_cert,
            )
        )
        if len(solutions) >= order.top_k:
            break

    return solutions, alt_opt_count, ((needs_escalation or has_multi_crimp_cap) and not solutions)
