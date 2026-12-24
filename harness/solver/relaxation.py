"""Soft-policy constraint atoms, adapter hints, and elastic MCS relaxation builders."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

from ..contracts import (
    BoardConnectorV2,
    HarnessTopologyV2,
    LockConstraint,
    RelaxationSuggestion,
    TargetSpec,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from .common import _compute_end_locks, move_cost_for_conductor
from .matching import min_cost_bipartite_matching
from .l1_bipartite import _build_l1_bipartite, _solve_l1_single_end
from .l2_flow import _solve_l2_dual_or_flow
from .l3_bnb import _solve_l3_constrained_bnb
from .mechanical import check_mechanical_mating


def _adapter_jumper_hint(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    host_conn: BoardConnectorV2,
    conflict_targets: Sequence[TargetSpec],
) -> str:
    """Compute human-readable passive adapter jumper mapping between conflicting target boards."""
    if len(conflict_targets) < 2:
        return "为冲突目标板加装无源转接板"

    per_slot_map: dict[tuple[str, str], dict[str, str]] = {}
    for ts in conflict_targets[:2]:
        tc = workspace.get_board(ts.board_id).get_connector(ts.connector_ref)
        conds, rlabels, edges, r2c = _build_l1_bipartite(
            workspace, order, stock, host_conn, (tc,), ts.end_id,
            is_host_movable=False, ignore_soft_policy=True,
        )
        m_res = min_cost_bipartite_matching(len(conds), len(rlabels), edges, canonical_lex=True)
        if m_res.feasible and m_res.assignment is not None:
            per_slot_map[(ts.board_id, ts.connector_ref)] = {
                conds[u].conductor_id: (r2c[v] or "PARK") for u, v in enumerate(m_res.assignment)
            }
    if len(per_slot_map) < 2:
        return "为冲突目标板加装无源转接板"

    t1, t2 = conflict_targets[0], conflict_targets[1]
    k1, k2 = (t1.board_id, t1.connector_ref), (t2.board_id, t2.connector_ref)
    same_board = t1.board_id == t2.board_id
    lbl1 = f"{t1.board_id}.{t1.connector_ref}" if same_board else t1.board_id
    lbl2 = f"{t2.board_id}.{t2.connector_ref}" if same_board else t2.board_id
    m1, m2 = per_slot_map[k1], per_slot_map[k2]
    diffs = [f"{m1[cid]}→{m2[cid]}({cid})" for cid in sorted(m1) if cid in m2 and m1[cid] != m2[cid]]
    if not diffs:
        return f"为 {lbl1}/{lbl2} 加装无源转接板"
    return f"加装无源转接板跳线适配 {lbl1}→{lbl2}: " + "、".join(diffs)


def _soft_order_with_atoms(
    base_order: WorkOrderV2,
    target_end: str,
    active_atoms: set[str],
) -> WorkOrderV2:
    """Construct a WorkOrderV2 keeping ONLY the soft constraints named in `active_atoms`."""
    movable = set(base_order.movable_ends)
    if f"FIXED_END:{target_end}" not in active_atoms:
        movable.add(target_end)
    if f"FIXED_END:{base_order.host_end_id}" not in active_atoms and base_order.host_end_id in base_order.movable_ends:
        movable.add(base_order.host_end_id)

    new_locks: list[LockConstraint] = []
    for end_id in sorted({base_order.host_end_id, target_end}):
        phys_kept = tuple(
            cav for cav in sorted(base_order.physical_locks_for_end(end_id))
            if f"LOCK_PHYSICAL:{end_id}:{cav}" in active_atoms
        )
        if phys_kept:
            new_locks.append(LockConstraint(kind="physical", end_id=end_id, cavities=phys_kept))
        empty_kept = tuple(
            cav for cav in sorted(base_order.empty_locks_for_end(end_id))
            if f"LOCK_EMPTY:{end_id}:{cav}" in active_atoms
        )
        if empty_kept:
            new_locks.append(LockConstraint(kind="empty", end_id=end_id, cavities=empty_kept))

    for lk in base_order.locks:
        if lk.kind == "signal":
            kept_sigs = tuple(s for s in lk.signals if f"LOCK_SIGNAL:{s}" in active_atoms)
            kept_nets = tuple(n for n in lk.nets if f"LOCK_NET:{n}" in active_atoms)
            if kept_sigs or kept_nets:
                new_locks.append(LockConstraint(kind="signal", signals=kept_sigs, nets=kept_nets))

    prot = frozenset(s for s in base_order.protected_signals if f"PROTECTED_SIGNAL:{s}" in active_atoms)
    max_moved = base_order.max_moved if (
        base_order.max_moved is not None and f"MAX_MOVED:{base_order.max_moved}" in active_atoms
    ) else None
    max_cavity_span = base_order.max_cavity_span if (
        base_order.max_cavity_span is not None and f"MAX_CAVITY_SPAN:{base_order.max_cavity_span}" in active_atoms
    ) else None
    max_by_end = tuple(
        (end_id, lim) for end_id, lim in base_order.max_moved_by_end
        if f"MAX_MOVED_END:{end_id}:{lim}" in active_atoms
    )
    return replace(
        base_order,
        movable_ends=frozenset(movable),
        locks=tuple(new_locks),
        protected_signals=prot,
        max_moved=max_moved,
        max_moved_by_end=max_by_end,
        max_cavity_span=max_cavity_span,
        top_k=1,
    )


def _collect_soft_atoms(order: WorkOrderV2, target_end: str) -> list[str]:
    atoms: list[str] = []
    if target_end not in order.movable_ends:
        atoms.append(f"FIXED_END:{target_end}")
    for end_id in sorted({order.host_end_id, target_end}):
        for cav in sorted(order.physical_locks_for_end(end_id)):
            atoms.append(f"LOCK_PHYSICAL:{end_id}:{cav}")
        for cav in sorted(order.empty_locks_for_end(end_id)):
            atoms.append(f"LOCK_EMPTY:{end_id}:{cav}")
    for lk in order.locks:
        if lk.kind == "signal":
            for s in lk.signals:
                atoms.append(f"LOCK_SIGNAL:{s}")
            for n in lk.nets:
                atoms.append(f"LOCK_NET:{n}")
    for s in sorted(order.protected_signals):
        atoms.append(f"PROTECTED_SIGNAL:{s}")
    if order.max_moved is not None:
        atoms.append(f"MAX_MOVED:{order.max_moved}")
    if order.max_cavity_span is not None:
        atoms.append(f"MAX_CAVITY_SPAN:{order.max_cavity_span}")
    for end_id, lim in order.max_moved_by_end:
        atoms.append(f"MAX_MOVED_END:{end_id}:{lim}")
    return list(dict.fromkeys(atoms))


def _elastic_min_unlock(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    host_conn: BoardConnectorV2,
    target_conns: Sequence[BoardConnectorV2],
    target_end: str,
    *,
    _compat_cache: dict[tuple[str, str, int], bool] | None = None,
) -> tuple[list[str], int, int] | None:
    """Use elastic penalty edges in L1 matching to find the exact minimum set of locks to relax."""
    catalog = workspace._catalog_index  # type: ignore[attr-defined]
    locked_conds, forbidden_dest = _compute_end_locks(
        workspace, order, stock, host_conn, target_conns, target_end, is_host_end=False, catalog=catalog
    )
    if not locked_conds and not forbidden_dest:
        return None

    # Build unconstrained hard-physical graph, then add high elastic penalty to lock violations.
    conds, rlabels, hard_edges, r2c = _build_l1_bipartite(
        workspace, order, stock, host_conn, target_conns, target_end,
        is_host_movable=False, ignore_soft_policy=True, _compat_cache=_compat_cache,
    )
    penalty = 100_000
    orig_cav_by_u = {
        u: next(t.cavity_id for t in c.terminals if t.end_id == target_end and not t.parked)
        for u, c in enumerate(conds)
    }

    elastic_edges: list[tuple[int, int, int]] = []
    for u, v, _ in hard_edges:
        cond = conds[u]
        orig_c = orig_cav_by_u[u]
        cand_c = r2c[v]
        if cand_c == orig_c:
            elastic_edges.append((u, v, 0))
            continue
        base_c = move_cost_for_conductor(order.cost_model, cond, target_end)
        viol = (1 if cond.conductor_id in locked_conds else 0) + (
            1 if (cand_c is not None and cand_c in forbidden_dest) else 0
        )
        elastic_edges.append((u, v, base_c + viol * penalty))

    m_res = min_cost_bipartite_matching(len(conds), len(rlabels), elastic_edges, canonical_lex=True)
    if not m_res.feasible or m_res.assignment is None:
        return None

    relaxed: set[str] = set()
    moved = 0
    real_cost = 0
    phys_locks = order.physical_locks_for_end(target_end)
    empty_locks = order.empty_locks_for_end(target_end)

    for u, v in enumerate(m_res.assignment):
        cond = conds[u]
        orig_c = orig_cav_by_u[u]
        cand_c = r2c[v]
        if cand_c == orig_c:
            continue
        moved += 1
        real_cost += move_cost_for_conductor(order.cost_model, cond, target_end)
        if orig_c in phys_locks:
            relaxed.add(f"LOCK_PHYSICAL:{target_end}:{orig_c}")
        elif cond.conductor_id in locked_conds:
            relaxed.add(f"PROTECTED_OR_SIGNAL_LOCK:{target_end}:{orig_c}")
        if cand_c is not None:
            if cand_c in phys_locks:
                relaxed.add(f"LOCK_PHYSICAL:{target_end}:{cand_c}")
            elif cand_c in empty_locks:
                relaxed.add(f"LOCK_EMPTY:{target_end}:{cand_c}")
            elif cand_c in forbidden_dest:
                relaxed.add(f"PROTECTED_OR_SIGNAL_LOCK:{target_end}:{cand_c}")

    if not relaxed:
        return None
    return sorted(relaxed), moved, real_cost


def _is_l1_feasible_for_order(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    host_conn: BoardConnectorV2,
    target_conns: Sequence[BoardConnectorV2],
    required_targets: Sequence[TargetSpec],
    target_end: str,
    *,
    _compat_cache: dict[tuple[str, str, int], bool] | None = None,
) -> tuple[bool, int, int]:
    both_movable = (order.host_end_id in order.movable_ends) and (target_end in order.movable_ends)
    if both_movable:
        sols_l2, escalate = _solve_l2_dual_or_flow(
            workspace, order, stock, host_conn, target_conns, required_targets, target_end,
            is_primary_requested=True,
        )
        if sols_l2:
            return True, sols_l2[0].moved_terminals, sols_l2[0].total_cost
        if escalate:
            outcome = _solve_l3_constrained_bnb(
                workspace, order, stock, host_conn, target_conns, required_targets, target_end,
                is_primary_requested=True,
            )
            if outcome.solutions:
                s0 = outcome.solutions[0]
                return True, s0.moved_terminals, s0.total_cost
        return False, 0, 0
    only_host = (order.host_end_id in order.movable_ends) and (target_end not in order.movable_ends)
    movable_end = order.host_end_id if only_host else target_end
    sols, _, escalate = _solve_l1_single_end(
        workspace, order, stock, host_conn, target_conns, required_targets,
        movable_end, is_host_movable=only_host, is_primary_requested=True,
        _compat_cache=_compat_cache,
    )
    if sols:
        return True, sols[0].moved_terminals, sols[0].total_cost
    if escalate:
        outcome = _solve_l3_constrained_bnb(
            workspace, order, stock, host_conn, target_conns, required_targets, target_end,
            is_primary_requested=True,
        )
        if outcome.solutions:
            s0 = outcome.solutions[0]
            return True, s0.moved_terminals, s0.total_cost
    return False, 0, 0


def _collect_soft_policy_mcs(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    harnesses: Sequence[HarnessTopologyV2],
    stock: HarnessTopologyV2,
    host_conn: BoardConnectorV2,
    target_conns: Sequence[BoardConnectorV2],
    targets_on_end: Sequence[TargetSpec],
    target_end: str,
    *,
    _compat_cache: dict[tuple[str, str, int], bool] | None = None,
) -> tuple[RelaxationSuggestion, ...]:
    """Generate and rank all soft-policy MCS relaxation suggestions."""
    catalog = workspace._catalog_index  # type: ignore[attr-defined]
    mcs_entries: list[tuple[int, int, str, str, tuple[str, ...], str, str | None, int | None]] = []

    # MCS 1: Check all other inventory harnesses in workspace for zero-move direct PASS.
    checked_hids = {h.harness_id for h in harnesses}
    for inv_h in workspace.inventory:
        if inv_h.harness_id in checked_hids:
            continue
        inv_ends = inv_h._end_index  # type: ignore[attr-defined]
        if order.host_end_id not in inv_ends or target_end not in inv_ends:
            continue
        if check_mechanical_mating(inv_ends[order.host_end_id], host_conn, catalog):
            continue
        if any(check_mechanical_mating(inv_ends[target_end], tc, catalog) for tc in target_conns):
            continue
        fixed_order = replace(order, candidate_harnesses=(inv_h.harness_id,), movable_ends=frozenset(), top_k=1)
        ok, mv, _ = _is_l1_feasible_for_order(
            workspace, fixed_order, inv_h, host_conn, target_conns, targets_on_end, target_end,
            _compat_cache=_compat_cache,
        )
        if ok and mv == 0:
            mcs_entries.append((
                0, 0, "SWITCH_STOCK",
                f"改用现有库存线束 {inv_h.harness_id} 可直接兼容（0 改针 PASS）",
                (f"HARNESS:{stock.harness_id}",), "PASS", inv_h.harness_id, 0,
            ))

    # MCS 2: Relax max_moved if set.
    if order.max_moved is not None:
        relaxed_o = replace(order, max_moved=None, top_k=1)
        ok, mv, cst = _is_l1_feasible_for_order(
            workspace, relaxed_o, stock, host_conn, target_conns, targets_on_end, target_end,
            _compat_cache=_compat_cache,
        )
        if ok:
            mcs_entries.append((
                cst, mv, "RELAX_MAX_MOVED",
                f"将最大改针上限 max_moved 从 {order.max_moved} 放宽至 {mv}（最少需移动 {mv} 个端子）",
                (f"MAX_MOVED:{order.max_moved}",), "REPIN" if mv else "PASS", stock.harness_id, mv,
            ))

    # MCS 2b: Relax max_cavity_span if set.
    if order.max_cavity_span is not None:
        relaxed_o = replace(order, max_cavity_span=None, top_k=1)
        ok, mv, cst = _is_l1_feasible_for_order(
            workspace, relaxed_o, stock, host_conn, target_conns, targets_on_end, target_end,
            _compat_cache=_compat_cache,
        )
        if ok:
            mcs_entries.append((
                cst, mv, "RELAX_MAX_CAVITY_SPAN",
                f"放宽最大跨孔距离限制 max_cavity_span（当前 {order.max_cavity_span}）后可改针完成（移动 {mv} 个端子）",
                (f"MAX_CAVITY_SPAN:{order.max_cavity_span}",), "REPIN" if mv else "PASS", stock.harness_id, mv,
            ))

    # MCS 3: Enable target-end repinning if currently fixed.
    if target_end not in order.movable_ends:
        relaxed_o = replace(order, movable_ends=order.movable_ends | {target_end}, max_moved=None, top_k=1)
        ok, mv, cst = _is_l1_feasible_for_order(
            workspace, relaxed_o, stock, host_conn, target_conns, targets_on_end, target_end,
            _compat_cache=_compat_cache,
        )
        if ok:
            mcs_entries.append((
                cst, mv, "ENABLE_END_REPIN",
                f"允许在 {target_end} 端退针改线（最少移动 {mv} 个端子）",
                (f"FIXED_END:{target_end}",), "REPIN" if mv else "PASS", stock.harness_id, mv,
            ))

    # MCS 4: Elastic minimal cavity unlock.
    unlock = _elastic_min_unlock(
        workspace, order, stock, host_conn, target_conns, target_end, _compat_cache=_compat_cache
    )
    if unlock is not None:
        unlocked_atoms, mv, cst = unlock
        mcs_entries.append((
            cst + 50 * len(unlocked_atoms), mv, "UNLOCK_CAVITY",
            f"最小解锁约束 {unlocked_atoms} 后可改针完成（移动 {mv} 个端子）",
            tuple(unlocked_atoms), "REPIN" if mv else "PASS", stock.harness_id, mv,
        ))

    # MCS 5: Enable allow_fix_miswired_protected if currently disabled.
    if not order.allow_fix_miswired_protected and order.protected_signals:
        relaxed_o = replace(
            order, allow_fix_miswired_protected=True, movable_ends=order.movable_ends | {target_end}, top_k=1
        )
        ok, mv, cst = _is_l1_feasible_for_order(
            workspace, relaxed_o, stock, host_conn, target_conns, targets_on_end, target_end,
            _compat_cache=_compat_cache,
        )
        if ok:
            mcs_entries.append((
                cst + 25, mv, "FIX_MISWIRED_PROTECTED",
                f"启用 allow_fix_miswired_protected=True 允许拔出已错插在电源/地保护孔位的故障线（移动 {mv} 端子）",
                ("ALLOW_FIX_MISWIRED_PROTECTED",), "REPIN" if mv else "PASS", stock.harness_id, mv,
            ))

    # MCS 6: Enable dual-end (A+B) repinning if currently single-end.
    if not (order.host_end_id in order.movable_ends and target_end in order.movable_ends):
        both_o = replace(order, movable_ends=order.movable_ends | {order.host_end_id, target_end}, top_k=1)
        sols_l2, _ = _solve_l2_dual_or_flow(
            workspace, both_o, stock, host_conn, target_conns, targets_on_end, target_end,
            is_primary_requested=True,
        )
        if sols_l2:
            s0 = sols_l2[0]
            mcs_entries.append((
                s0.total_cost, s0.moved_terminals, "ENABLE_BOTH_ENDS",
                f"放开 {order.host_end_id}+{target_end} 双端协同改针可解（移动 {s0.moved_terminals} 端子，代价 {s0.total_cost}）",
                (f"FIXED_END:{order.host_end_id}",), s0.verdict, stock.harness_id, s0.moved_terminals,
            ))

    mcs_entries.sort(key=lambda item: (item[0], item[1], item[2]))
    seen_mcs: set[tuple[str, tuple[str, ...]]] = set()
    final_relaxations: list[RelaxationSuggestion] = []
    for cst, mv, kind, desc, rc, rv, hid, smoves in mcs_entries:
        key = (kind, rc)
        if key in seen_mcs:
            continue
        seen_mcs.add(key)
        final_relaxations.append(
            RelaxationSuggestion(
                rank=len(final_relaxations) + 1,
                kind=kind,
                description=desc,
                relaxed_constraints=rc,
                estimated_cost=cst,
                resulting_verdict=rv,
                suggested_harness_id=hid,
                suggested_moves=smoves,
            )
        )
    return tuple(final_relaxations)
