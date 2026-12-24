"""Exact UNSAT diagnostics: Hall witnesses, QuickXplain MUS and elastic MCS relaxations."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Sequence

from dataclasses import replace

from ..contracts import (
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
from .common import (
    DEFAULT_MAX_Y_BRANCH_COMBOS,
    _apply_single_end_assignment,
    _compatible_across_targets,
    _connector_cavities,
    _assembly_findings_for_targets,
)
from .matching import min_cost_bipartite_matching
from .l1_bipartite import _build_l1_bipartite
from .l3_bnb import _solve_l3_y_branch
from .mechanical import check_mechanical_mating
from .relaxation import (
    _adapter_jumper_hint,
    _collect_soft_atoms,
    _collect_soft_policy_mcs,
    _is_l1_feasible_for_order,
    _soft_order_with_atoms,
)


class InconclusiveHallWitness(Exception):
    """A fixed-host matching cannot certify a movable-host order."""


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


def diagnose_unsat(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    harnesses: Sequence[HarnessTopologyV2],
    required_targets: Sequence[TargetSpec],
    *,
    mechanical_findings: tuple[CompatibilityFinding, ...] = (),
    max_y_branch_combos: int = DEFAULT_MAX_Y_BRANCH_COMBOS,
) -> UnsatCertificate:
    """Two-stage exact UNSAT diagnostic engine producing Hall witnesses, MUS and ranked MCS."""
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
            diagnosed_harness_id=harnesses[0].harness_id,
            reason="候选库存线束胶壳型号、孔数或防呆键位与目标板端连接器不匹配",
            findings=mechanical_findings,
            relaxations=tuple(relaxations),
        )

    if len(mech_ok_harnesses) > 1:
        # Prefer a stock that only needs policy relaxation to one requiring hardware changes.
        alternatives = [
            diagnose_unsat(workspace, order, (h,), required_targets, max_y_branch_combos=max_y_branch_combos)
            for h in mech_ok_harnesses
        ]
        priority = {"SOFT_POLICY": 0, "ELECTRICAL_REDLINE": 1, "HARD_PHYSICAL": 2}
        return min(alternatives, key=lambda c: (priority[c.stage], c.diagnosed_harness_id))
    stock = mech_ok_harnesses[0]
    refs_per_board: dict[str, set[str]] = defaultdict(set)
    for ts in order.targets:
        refs_per_board[ts.board_id].add(ts.connector_ref)
    ends_per_board_conn: dict[tuple[str, str], set[str]] = defaultdict(set)
    for ts in required_targets:
        ends_per_board_conn[(ts.board_id, ts.connector_ref)].add(ts.end_id)

    # --- STAGE 1: Hard Physical Feasibility across EVERY required end (strip all soft policy) ---
    hard_topo = stock
    stage1_cache: dict[str, dict[tuple[str, str, int], bool]] = {}
    for end_id in target_ends:
        targets_on_end = [ts for ts in required_targets if ts.end_id == end_id]
        target_conns = [
            workspace.get_board(ts.board_id).get_connector(ts.connector_ref) for ts in targets_on_end
        ]
        end_compat_cache: dict[tuple[str, str, int], bool] = {}
        stage1_cache[end_id] = end_compat_cache
        conds, rlabels, hard_edges, r2c = _build_l1_bipartite(
            workspace, order, stock, host_conn, target_conns, end_id,
            is_host_movable=False, ignore_soft_policy=True, _compat_cache=end_compat_cache,
        )
        hard_res = min_cost_bipartite_matching(len(conds), len(rlabels), hard_edges, canonical_lex=True)

        if not hard_res.feasible:
            left_ids = tuple(conds[u].conductor_id for u in hard_res.hall_left)
            right_cavs = tuple(r2c[v] for v in hard_res.hall_right if r2c[v] is not None)

            slot_keys: list[str] = []
            ts_by_slot: dict[str, TargetSpec] = {}
            for ts in targets_on_end:
                if len(ends_per_board_conn[(ts.board_id, ts.connector_ref)]) > 1:
                    key = f"{ts.board_id}.{ts.connector_ref}[{ts.end_id}]"
                elif len(refs_per_board[ts.board_id]) > 1:
                    key = f"{ts.board_id}.{ts.connector_ref}"
                else:
                    key = ts.board_id
                if key not in ts_by_slot:
                    slot_keys.append(key)
                    ts_by_slot[key] = ts

            def _slots_hard_consistent(sub_slots: list[str]) -> bool:
                if not sub_slots:
                    return True
                sub_conns = [
                    workspace.get_board(ts_by_slot[k].board_id).get_connector(ts_by_slot[k].connector_ref)
                    for k in sub_slots
                ]
                c_sub, rl_sub, e_sub, _ = _build_l1_bipartite(
                    workspace, order, stock, host_conn, sub_conns, end_id,
                    is_host_movable=False, ignore_soft_policy=True,
                )
                return min_cost_bipartite_matching(len(c_sub), len(rl_sub), e_sub).feasible

            min_conflict = (
                tuple(quickxplain([], slot_keys, _slots_hard_consistent))
                if len(slot_keys) > 1
                else tuple(slot_keys)
            )
            if len(min_conflict) < len(slot_keys) and min_conflict:
                min_conns = [
                    workspace.get_board(ts_by_slot[k].board_id).get_connector(ts_by_slot[k].connector_ref)
                    for k in min_conflict
                ]
                min_conds, min_rlabels, min_edges, min_r2c = _build_l1_bipartite(
                    workspace, order, stock, host_conn, min_conns, end_id,
                    is_host_movable=False, ignore_soft_policy=True,
                )
                min_res = min_cost_bipartite_matching(len(min_conds), len(min_rlabels), min_edges, canonical_lex=True)
                if not min_res.feasible and min_res.hall_left:
                    left_ids = tuple(min_conds[u].conductor_id for u in min_res.hall_left)
                    right_cavs = tuple(min_r2c[v] for v in min_res.hall_right if min_r2c[v] is not None)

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

            conflict_specs = [ts_by_slot[b] for b in min_conflict if b in ts_by_slot]
            if order.host_end_id in order.movable_ends:
                conns = [workspace.get_board(t.board_id).get_connector(t.connector_ref) for t in conflict_specs]
                available = set.intersection(*(set(_connector_cavities(tc, catalog)) for tc in conns))
                # Each left vertex must include edges reachable by moving its host terminal.
                expanded = {
                    cav for cav in available for wire in conds for pin in host_conn.pins
                    if _compatible_across_targets(pin, conns, cav, wire, catalog.get(host_conn.part_number), catalog)
                }
                if len(expanded) < len(conds) and not any(c.is_floating for c in conds):
                    left_ids = tuple(c.conductor_id for c in conds)
                    right_cavs = tuple(sorted(expanded))
                    witness_reason = (
                        f"计入主机端移动后，{len(left_ids)} 根导线仅有 {len(right_cavs)} 个可用孔位 {list(right_cavs)}"
                    )
                    witness = HallWitness(left_ids, right_cavs, min_conflict, witness_reason)
                elif expanded.difference(right_cavs):
                    if len(target_ends) == 1 and _is_l1_feasible_for_order(
                        workspace, _soft_order_with_atoms(order, end_id, set()), stock,
                        host_conn, target_conns, targets_on_end, end_id,
                    )[0]:
                        # Fixed-host Hall failed but the relaxed dual-end order is feasible.
                        # Skip the fixed-host assembly check and compute a policy MUS.
                        hard_topo = None
                        break
                    raise InconclusiveHallWitness("主机端可移动，单端 Hall 见证无法证明全局不可行")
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
            relaxations_tuple = tuple(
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
                diagnosed_harness_id=stock.harness_id,
                reason=f"硬物理拓扑冲突：{witness_reason}",
                hall_witnesses=(witness,),
                minimal_conflict_boards=min_conflict,
                relaxations=relaxations_tuple,
            )

        assert hard_res.assignment is not None
        hard_cav_map = {conds[u].conductor_id: r2c[v] for u, v in enumerate(hard_res.assignment)}
        hard_topo = _apply_single_end_assignment(hard_topo, end_id, hard_cav_map)

    # Check if hard-physical matching violated assembly-level electrical redlines (e.g. current capacity / missing GND).
    asm_findings = () if hard_topo is None else _assembly_findings_for_targets(
        workspace, order, hard_topo, required_targets, max_y_branch_combos=max_y_branch_combos
    )
    if asm_findings:
        relax_list: list[RelaxationSuggestion] = []
        if any(f.code in ("CURRENT_CAPACITY_EXCEEDED", "RETURN_CAPACITY_EXCEEDED",
                          "UNWIRED_POWER_RAIL", "UNWIRED_SIGNAL_PIN", "MISSING_COMMON_GROUND") for f in asm_findings):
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
            diagnosed_harness_id=stock.harness_id,
            reason="满足单脚匹配但触发整束电气/载流/共地红线：" + "；".join(f.message for f in asm_findings[:3]),
            findings=asm_findings,
            relaxations=tuple(relax_list),
        )

    # --- STAGE 2: Soft Policy Conflict (QuickXplain MUS + Elastic MCS) ---
    target_end = target_ends[0]
    targets_on_end = [ts for ts in required_targets if ts.end_id == target_end]
    target_conns = [workspace.get_board(ts.board_id).get_connector(ts.connector_ref) for ts in targets_on_end]

    if len(target_ends) > 1:
        atoms = list(dict.fromkeys(a for eid in target_ends for a in _collect_soft_atoms(order, eid)))

        def _multi_end_order(sub_atoms: set[str]) -> WorkOrderV2:
            base = _soft_order_with_atoms(order, target_ends[0], sub_atoms)
            movable = set(base.movable_ends)
            extra_locks = list(base.locks)
            for eid in target_ends[1:]:
                if f"FIXED_END:{eid}" not in sub_atoms:
                    movable.add(eid)
                phys = tuple(c for c in sorted(order.physical_locks_for_end(eid)) if f"LOCK_PHYSICAL:{eid}:{c}" in sub_atoms)
                if phys:
                    extra_locks.append(LockConstraint(kind="physical", end_id=eid, cavities=phys))
                emp = tuple(c for c in sorted(order.empty_locks_for_end(eid)) if f"LOCK_EMPTY:{eid}:{c}" in sub_atoms)
                if emp:
                    extra_locks.append(LockConstraint(kind="empty", end_id=eid, cavities=emp))
            return replace(base, movable_ends=frozenset(movable), locks=tuple(extra_locks))

        def _atoms_consistent(sub_atoms: list[str]) -> bool:
            test_order = _multi_end_order(set(sub_atoms))
            return bool(
                _solve_l3_y_branch(
                    workspace, test_order, stock, host_conn, required_targets,
                    is_primary_requested=True, max_y_branch_combos=max_y_branch_combos,
                )
            )
    else:
        atoms = _collect_soft_atoms(order, target_end)
        shared_compat = stage1_cache.get(target_end, {})

        def _atoms_consistent(sub_atoms: list[str]) -> bool:
            test_order = _soft_order_with_atoms(order, target_end, set(sub_atoms))
            ok, _, _ = _is_l1_feasible_for_order(
                workspace, test_order, stock, host_conn, target_conns, targets_on_end, target_end,
                _compat_cache=shared_compat,
            )
            return ok

    mus: tuple[str, ...] = ()
    if atoms and _atoms_consistent([]) and not _atoms_consistent(atoms):
        mus = tuple(quickxplain([], atoms, _atoms_consistent))

    final_relaxations = _collect_soft_policy_mcs(
        workspace, order, harnesses, stock, host_conn, target_conns, targets_on_end, target_end,
        _compat_cache=stage1_cache.get(target_end),
    )

    reason = "硬物理拓扑可行，但与当前工单策略约束冲突"
    if mus:
        reason += f"（最小冲突约束集 MUS: {list(mus)}）"
    return UnsatCertificate(
        stage="SOFT_POLICY",
        diagnosed_harness_id=stock.harness_id,
        reason=reason,
        minimal_unsat_constraints=mus,
        relaxations=final_relaxations,
    )
