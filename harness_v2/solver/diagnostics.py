"""Exact UNSAT diagnostics: Hall witnesses, QuickXplain MUS and elastic MCS relaxations."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace

from ..contracts import (
    BoardConnectorV2,
    CompatibilityFinding,
    HallWitness,
    HarnessTopologyV2,
    LockConstraint,
    RelaxationSuggestion,
    TargetSpec,
    UnsatCertificate,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from .electrical import check_mechanical_mating
from .flow import min_cost_bipartite_matching


def quickxplain(
    background: list[str],
    candidates: list[str],
    is_consistent: Callable[[list[str]], bool],
) -> list[str]:
    """Junker's QuickXplain algorithm returning an exact Minimal Unsatisfiable Subset (MUS).

    Precondition: is_consistent(background) is True and is_consistent(background + candidates) is False.
    """
    if not candidates:
        return []
    if len(candidates) == 1:
        return list(candidates)

    mid = len(candidates) // 2
    c1 = candidates[:mid]
    c2 = candidates[mid:]

    if not is_consistent(background + c1):
        d2: list[str] = []
    else:
        d2 = quickxplain(background + c1, c2, is_consistent)

    if not is_consistent(background + d2):
        d1: list[str] = []
    else:
        d1 = quickxplain(background + d2, c1, is_consistent)

    return d1 + d2


def _adapter_jumper_hint(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    host_conn: BoardConnectorV2,
    conflict_targets: Sequence[TargetSpec],
) -> str:
    """Compute human-readable passive adapter jumper mapping between conflicting target boards."""
    from .engine import _build_l1_bipartite

    if len(conflict_targets) < 2:
        return "为冲突目标板加装无源转接板"

    per_board_map: dict[str, dict[str, str]] = {}
    for ts in conflict_targets[:2]:
        tc = workspace.get_board(ts.board_id).get_connector(ts.connector_ref)
        conds, rlabels, edges, r2c = _build_l1_bipartite(
            workspace, order, stock, host_conn, (tc,), ts.end_id,
            is_host_movable=False, ignore_soft_policy=True,
        )
        m_res = min_cost_bipartite_matching(len(conds), len(rlabels), edges, canonical_lex=True)
        if m_res.feasible and m_res.assignment is not None:
            per_board_map[ts.board_id] = {
                conds[u].conductor_id: (r2c[v] or "PARK") for u, v in enumerate(m_res.assignment)
            }
    if len(per_board_map) < 2:
        return "为冲突目标板加装无源转接板"

    b1, b2 = conflict_targets[0].board_id, conflict_targets[1].board_id
    m1, m2 = per_board_map[b1], per_board_map[b2]
    diffs = [f"{m1[cid]}→{m2[cid]}({cid})" for cid in sorted(m1) if cid in m2 and m1[cid] != m2[cid]]
    if not diffs:
        return f"为 {b1}/{b2} 加装无源转接板"
    return f"加装无源转接板跳线适配 {b1}→{b2}: " + "、".join(diffs)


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
) -> tuple[list[str], int, int] | None:
    """Use elastic penalty edges in L1 matching to find the exact minimum set of locks to relax."""
    from .engine import _build_l1_bipartite, _compute_end_locks, move_cost_for_conductor

    catalog = workspace.connector_catalog_map()
    locked_conds, forbidden_dest = _compute_end_locks(
        order, stock, host_conn, target_conns, target_end, is_host_end=False, catalog=catalog
    )
    if not locked_conds and not forbidden_dest:
        return None

    # Build unconstrained hard-physical graph, then add high elastic penalty to lock violations.
    conds, rlabels, hard_edges, r2c = _build_l1_bipartite(
        workspace, order, stock, host_conn, target_conns, target_end,
        is_host_movable=False, ignore_soft_policy=True,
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
        viol = 0
        if cond.conductor_id in locked_conds:
            viol += 1
        if cand_c is not None and cand_c in forbidden_dest:
            viol += 1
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
) -> tuple[bool, int, int]:
    from .engine import _solve_l1_single_end

    only_host = (order.host_end_id in order.movable_ends) and (target_end not in order.movable_ends)
    movable_end = order.host_end_id if only_host else target_end
    sols, _, _ = _solve_l1_single_end(
        workspace, order, stock, host_conn, target_conns, required_targets,
        movable_end, is_host_movable=only_host, is_primary_requested=True,
    )
    if not sols:
        return False, 0, 0
    return True, sols[0].moved_terminals, sols[0].total_cost


def diagnose_unsat(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    harnesses: Sequence[HarnessTopologyV2],
    required_targets: Sequence[TargetSpec],
    *,
    mechanical_findings: tuple[CompatibilityFinding, ...] = (),
) -> UnsatCertificate:
    """Two-stage exact UNSAT diagnostic engine producing Hall witnesses, MUS and ranked MCS."""
    from .engine import (
        _apply_single_end_assignment,
        _assembly_findings_for_targets,
        _build_l1_bipartite,
        _solve_l2_dual_or_flow,
    )

    catalog = workspace.connector_catalog_map()
    host_conn = workspace.get_board(order.host_board_id).get_connector(order.host_connector_ref)
    target_ends = sorted({t.end_id for t in required_targets})

    # Find mechanically compatible candidate harness (if any).
    mech_ok_harnesses: list[HarnessTopologyV2] = []
    for stock in harnesses:
        ends_map = stock.end_map()
        if order.host_end_id not in ends_map:
            continue
        if check_mechanical_mating(ends_map[order.host_end_id], host_conn, catalog):
            continue
        ok = True
        for ts in required_targets:
            if ts.end_id not in ends_map:
                ok = False
                break
            tc = workspace.get_board(ts.board_id).get_connector(ts.connector_ref)
            if check_mechanical_mating(ends_map[ts.end_id], tc, catalog):
                ok = False
                break
        if ok:
            mech_ok_harnesses.append(stock)

    if not mech_ok_harnesses:
        relaxations: list[RelaxationSuggestion] = [
            RelaxationSuggestion(
                rank=1,
                kind="REHOUSE",
                description="允许更换兼容系列与防呆键位的连接器胶壳（allow_rehouse=True）或改用机械配对的库存线束",
                relaxed_constraints=("MECHANICAL_MATING",),
                estimated_cost=order.cost_model.rehouse_cost,
            )
        ]
        return UnsatCertificate(
            stage="MECHANICAL",
            reason="候选库存线束胶壳型号、孔数或防呆键位与目标板端连接器不匹配",
            findings=mechanical_findings,
            relaxations=tuple(relaxations),
        )

    stock = mech_ok_harnesses[0]
    target_end = target_ends[0]
    target_conns = [workspace.get_board(ts.board_id).get_connector(ts.connector_ref) for ts in required_targets if ts.end_id == target_end]
    targets_on_end = [ts for ts in required_targets if ts.end_id == target_end]

    # --- STAGE 1: Hard Physical Feasibility (strip all soft policy constraints) ---
    conds, rlabels, hard_edges, r2c = _build_l1_bipartite(
        workspace, order, stock, host_conn, target_conns, target_end,
        is_host_movable=False, ignore_soft_policy=True,
    )
    hard_res = min_cost_bipartite_matching(len(conds), len(rlabels), hard_edges, canonical_lex=True)

    if not hard_res.feasible:
        left_ids = tuple(conds[u].conductor_id for u in hard_res.hall_left)
        right_cavs = tuple(r2c[v] for v in hard_res.hall_right if r2c[v] is not None)

        # QuickXplain over target boards to isolate minimal conflicting board subset.
        board_keys = [ts.board_id for ts in targets_on_end]
        ts_by_board = {ts.board_id: ts for ts in targets_on_end}

        def _boards_hard_consistent(sub_boards: list[str]) -> bool:
            if not sub_boards:
                return True
            sub_conns = [
                workspace.get_board(b).get_connector(ts_by_board[b].connector_ref)
                for b in sub_boards
            ]
            c_sub, rl_sub, e_sub, _ = _build_l1_bipartite(
                workspace, order, stock, host_conn, sub_conns, target_end,
                is_host_movable=False, ignore_soft_policy=True,
            )
            return min_cost_bipartite_matching(len(c_sub), len(rl_sub), e_sub).feasible

        min_conflict = tuple(quickxplain([], board_keys, _boards_hard_consistent)) if len(board_keys) > 1 else tuple(board_keys)
        witness_reason = (
            f"导线集 {list(left_ids)}（共 {len(left_ids)} 根）在目标板 {list(min_conflict)} 下"
            f"仅共有 {len(right_cavs)} 个可用目标孔位 {list(right_cavs)}（|N(S)| < |S|）"
        )
        witness = HallWitness(
            left_set=left_ids,
            right_neighbors=right_cavs,
            target_boards=min_conflict,
            reason=witness_reason,
        )

        conflict_specs = [ts_by_board[b] for b in min_conflict if b in ts_by_board]
        raw_mcs: list[tuple[int, str, str, tuple[str, ...], str | None, int | None]] = [
            (
                order.cost_model.new_harness_cost,
                "SPLIT_HARNESS_FAMILY",
                f"将冲突版本 {list(min_conflict)} 拆分为独立线束（每组兼容版本单独配线）",
                tuple(f"TARGET_GROUP:{b}" for b in min_conflict),
                None,
                None,
            ),
            (
                order.cost_model.adapter_board_cost,
                "ADAPTER_BOARD",
                _adapter_jumper_hint(workspace, order, stock, host_conn, conflict_specs),
                tuple(f"TARGET_GROUP:{b}" for b in min_conflict),
                None,
                None,
            ),
        ]
        raw_mcs.sort(key=lambda item: (item[0], item[1]))
        relaxations = tuple(
            RelaxationSuggestion(
                rank=idx,
                kind=kind,
                description=desc,
                relaxed_constraints=rc,
                estimated_cost=cost,
                resulting_verdict="PASS",
                suggested_harness_id=hid,
                suggested_moves=smoves,
            )
            for idx, (cost, kind, desc, rc, hid, smoves) in enumerate(raw_mcs, 1)
        )
        return UnsatCertificate(
            stage="HARD_PHYSICAL",
            reason=f"硬物理拓扑冲突：{witness_reason}",
            hall_witnesses=(witness,),
            minimal_conflict_boards=min_conflict,
            relaxations=relaxations,
        )

    # Check if hard-physical matching violated assembly-level electrical redlines (e.g. current capacity / missing GND).
    assert hard_res.assignment is not None
    hard_cav_map = {conds[u].conductor_id: r2c[v] for u, v in enumerate(hard_res.assignment)}
    hard_topo = _apply_single_end_assignment(stock, target_end, hard_cav_map)
    asm_findings = _assembly_findings_for_targets(workspace, order, hard_topo, required_targets)
    if asm_findings:
        relax_list: list[RelaxationSuggestion] = []
        if any(f.code in ("CURRENT_CAPACITY_EXCEEDED", "UNWIRED_SIGNAL_PIN", "MISSING_COMMON_GROUND") for f in asm_findings):
            relax_list.append(
                RelaxationSuggestion(
                    rank=1,
                    kind="ADD_WIRE",
                    description="允许增补并联电源/地或缺失信号导线（allow_add_wire=True）以满足载流与电气完备要求",
                    relaxed_constraints=("ALLOW_ADD_WIRE",),
                    estimated_cost=order.cost_model.add_wire_cost,
                    resulting_verdict="REPIN",
                )
            )
        return UnsatCertificate(
            stage="ELECTRICAL_REDLINE",
            reason="满足单脚匹配但触发整束电气/载流/共地红线：" + "；".join(f.message for f in asm_findings[:3]),
            findings=asm_findings,
            relaxations=tuple(relax_list),
        )

    # --- STAGE 2: Soft Policy Conflict (QuickXplain MUS + Elastic MCS) ---
    atoms = _collect_soft_atoms(order, target_end)

    def _atoms_consistent(sub_atoms: list[str]) -> bool:
        test_order = _soft_order_with_atoms(order, target_end, set(sub_atoms))
        ok, _, _ = _is_l1_feasible_for_order(
            workspace, test_order, stock, host_conn, target_conns, targets_on_end, target_end
        )
        return ok

    mus: tuple[str, ...] = ()
    if atoms and _atoms_consistent([]) and not _atoms_consistent(atoms):
        mus = tuple(quickxplain([], atoms, _atoms_consistent))

    mcs_entries: list[tuple[int, int, str, str, tuple[str, ...], str, str | None, int | None]] = []

    # MCS 1: Check all other inventory harnesses in workspace for zero-move direct PASS.
    checked_hids = {h.harness_id for h in harnesses}
    for inv_h in workspace.inventory:
        if inv_h.harness_id in checked_hids:
            continue
        if order.host_end_id not in inv_h.end_map() or target_end not in inv_h.end_map():
            continue
        if check_mechanical_mating(inv_h.end_map()[order.host_end_id], host_conn, catalog):
            continue
        if any(check_mechanical_mating(inv_h.end_map()[target_end], tc, catalog) for tc in target_conns):
            continue
        fixed_order = replace(order, candidate_harnesses=(inv_h.harness_id,), movable_ends=frozenset(), top_k=1)
        ok, mv, cst = _is_l1_feasible_for_order(
            workspace, fixed_order, inv_h, host_conn, target_conns, targets_on_end, target_end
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
            workspace, relaxed_o, stock, host_conn, target_conns, targets_on_end, target_end
        )
        if ok:
            mcs_entries.append((
                cst, mv, "RELAX_MAX_MOVED",
                f"将最大改针上限 max_moved 从 {order.max_moved} 放宽至 {mv}（最少需移动 {mv} 个端子）",
                (f"MAX_MOVED:{order.max_moved}",), "REPIN" if mv else "PASS", stock.harness_id, mv,
            ))

    # MCS 3: Enable target-end repinning if currently fixed.
    if target_end not in order.movable_ends:
        relaxed_o = replace(order, movable_ends=order.movable_ends | {target_end}, max_moved=None, top_k=1)
        ok, mv, cst = _is_l1_feasible_for_order(
            workspace, relaxed_o, stock, host_conn, target_conns, targets_on_end, target_end
        )
        if ok:
            mcs_entries.append((
                cst, mv, "ENABLE_END_REPIN",
                f"允许在 {target_end} 端退针改线（最少移动 {mv} 个端子）",
                (f"FIXED_END:{target_end}",), "REPIN" if mv else "PASS", stock.harness_id, mv,
            ))

    # MCS 4: Elastic minimal cavity unlock.
    unlock = _elastic_min_unlock(workspace, order, stock, host_conn, target_conns, target_end)
    if unlock is not None:
        unlocked_atoms, mv, cst = unlock
        mcs_entries.append((
            cst + 50 * len(unlocked_atoms), mv, "UNLOCK_CAVITY",
            f"最小解锁约束 {unlocked_atoms} 后可改针完成（移动 {mv} 个端子）",
            tuple(unlocked_atoms), "REPIN" if mv else "PASS", stock.harness_id, mv,
        ))

    # MCS 5: Enable allow_fix_miswired_protected if currently disabled.
    if not order.allow_fix_miswired_protected and order.protected_signals:
        relaxed_o = replace(order, allow_fix_miswired_protected=True, movable_ends=order.movable_ends | {target_end}, top_k=1)
        ok, mv, cst = _is_l1_feasible_for_order(
            workspace, relaxed_o, stock, host_conn, target_conns, targets_on_end, target_end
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

    reason = "硬物理拓扑可行，但与当前工单策略约束冲突"
    if mus:
        reason += f"（最小冲突约束集 MUS: {list(mus)}）"
    return UnsatCertificate(
        stage="SOFT_POLICY",
        reason=reason,
        minimal_unsat_constraints=mus,
        relaxations=tuple(final_relaxations),
    )
