"""Independent solution-field, secondary-rank, solver-level, and bounded optimality verification."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace

from ..contracts import HarnessTopologyV2, SolveResultV2, SolveSolutionV2, TargetSpec, TerminalRef, WorkOrderV2, WorkspaceEvidenceV2
from .actions import (
    _rc_cycle_complexity, _rc_end_locks, _rc_expected_action_tier,
    _rc_move_cost, _rc_verify_action_list, _rc_verify_moves_locks_cost,
)
from .certificates import _rc_spare_slot, _rc_verify_dual_certificate
from .circuit import _rc_simulate_assembly
from .matrix_check import DEFAULT_MAX_Y_BRANCH_COMBOS, _rc_verify_y_branch_combos
from .rules import RecheckErrorV2, _rc_pair_ok
from .span_check import _rc_check_move_span, _rc_connector_cavities

_DEFAULT_OPT_REFUTE_BUDGET = 2048


class OptimalityRefutedError(RecheckErrorV2):
    """Raised when an optimality_proven=True claim is refuted or structurally inadmissible."""


def _is_y_branch_topology(stock: HarnessTopologyV2, required_targets: Sequence[TargetSpec]) -> bool:
    target_ends = {t.end_id for t in required_targets}
    return len(target_ends) > 1 or len(stock.ends) > 2 or any(c.is_branch for c in stock.conductors)


def _topo_sig(harness_id: str, topo: HarnessTopologyV2) -> tuple:
    return (
        harness_id,
        tuple(
            (c.conductor_id, tuple((t.end_id, t.cavity_id, t.parked) for t in c.terminals))
            for c in topo.conductors
        ),
    )


def _rc_verify_solver_level_and_scope(
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    required_targets: Sequence[TargetSpec],
    solve_result: SolveResultV2,
) -> None:
    """Reject structurally inconsistent solver_level or inadmissible optimality claims."""
    if solve_result.solver_level not in ("L1", "L2", "L3"):
        raise RecheckErrorV2(f"未知求解层级: {solve_result.solver_level!r}")
    is_y = _is_y_branch_topology(stock, required_targets)
    if is_y:
        if solve_result.solver_level != "L3":
            raise RecheckErrorV2(f"多分支拓扑求解层级必须为 L3，收到 {solve_result.solver_level!r}")
        if solve_result.verdict in ("PASS", "REPIN") and solve_result.optimality_proven:
            raise OptimalityRefutedError("多分支启发式求解缺少最优性证书，不得声明 optimality_proven=True")
        return
    target_end = next(iter({t.end_id for t in required_targets}))
    both_movable = (order.host_end_id in order.movable_ends) and (target_end in order.movable_ends)
    if solve_result.solver_level == "L1" and (both_movable or order.allow_add_wire):
        raise RecheckErrorV2("双端改针或允许补线工单不得声明 L1 求解层级")
    if solve_result.solver_level == "L2" and not (both_movable or order.allow_add_wire):
        raise OptimalityRefutedError("单端且禁补线工单不得声明 L2 求解层级")


def _rc_verify_solution_fields(
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    sol: SolveSolutionV2,
    *,
    matrix_boards: tuple[set[str], set[str]] | None = None,
) -> None:
    """Independently verify action_tier, cycle_complexity, and board compatibility lists."""
    expected_tier = _rc_expected_action_tier(order, sol.harness_id, sol.moves)
    if sol.action_tier != expected_tier:
        raise RecheckErrorV2(f"独立重算处置层级 Tier {expected_tier} 与宣称 Tier {sol.action_tier} 不一致")
    expected_cycles = _rc_cycle_complexity(stock, sol.candidate.topology)
    if sol.cycle_complexity != expected_cycles:
        raise RecheckErrorV2(
            f"独立重算置换环复杂度 {expected_cycles} 与宣称 {sol.cycle_complexity} 不一致"
        )
    if len(sol.compatible_boards) != len(set(sol.compatible_boards)):
        raise RecheckErrorV2("方案 compatible_boards 包含重复板卡")
    if len(sol.incompatible_boards) != len(set(sol.incompatible_boards)):
        raise RecheckErrorV2("方案 incompatible_boards 包含重复板卡")
    if matrix_boards is not None:
        compat_boards, incompat_boards = matrix_boards
        if set(sol.compatible_boards) != compat_boards or set(sol.incompatible_boards) != incompat_boards:
            raise RecheckErrorV2(
                f"主方案兼容板卡列表与独立矩阵复核不一致 "
                f"(claimed_compat={list(sol.compatible_boards)}, expected_compat={sorted(compat_boards)}; "
                f"claimed_incompat={list(sol.incompatible_boards)}, expected_incompat={sorted(incompat_boards)})"
            )


def _rc_verify_secondary_solutions(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    required_targets: Sequence[TargetSpec],
    solve_result: SolveResultV2,
    *,
    max_y_branch_combos: int = DEFAULT_MAX_Y_BRANCH_COMBOS,
) -> None:
    """Independently verify every ranked secondary solution in solve_result.solutions[1:]."""
    primary = solve_result.primary_solution
    if primary is None or len(solve_result.solutions) <= 1:
        return
    inv_map = workspace.inventory_map()
    seen_sigs = {_topo_sig(primary.harness_id, primary.candidate.topology)}
    by_end_req: dict[str, list[TargetSpec]] = defaultdict(list)
    for t in required_targets:
        by_end_req[t.end_id].append(t)
    req_board_ids = {t.board_id for t in required_targets}

    for expected_rank, sol in enumerate(solve_result.solutions[1:], 2):
        if sol.rank != expected_rank:
            raise RecheckErrorV2(f"备选方案排序编号不连续: 预期 {expected_rank}, 收到 {sol.rank}")
        cand = sol.candidate
        if (cand.snapshot_id != workspace.snapshot_id or cand.harness_id != sol.harness_id
                or cand.source_order_id != order.order_id or cand.topology.harness_id != sol.harness_id):
            raise RecheckErrorV2(f"备选方案 #{sol.rank} 候选线序身份或来源工单不符")
        if sol.harness_id not in inv_map or (
            order.candidate_harnesses and sol.harness_id not in order.candidate_harnesses
        ):
            raise RecheckErrorV2(f"备选方案 #{sol.rank} 线束 {sol.harness_id} 不在工单库存范围内")
        sig = _topo_sig(sol.harness_id, cand.topology)
        if sig in seen_sigs:
            raise RecheckErrorV2(f"备选方案 #{sol.rank} 与已有方案拓扑重复")
        seen_sigs.add(sig)

        sec_stock = inv_map[sol.harness_id]
        _rc_verify_moves_locks_cost(
            workspace, order, sec_stock, cand.topology, required_targets,
            sol.moved_terminals, sol.total_cost, sol.verdict,
        )
        if len(by_end_req) <= 1:
            for t in required_targets:
                hb = t.host_board_id or order.host_board_id
                hc = t.host_connector_ref or order.host_connector_ref
                tc = workspace.get_board(t.board_id).get_connector(t.connector_ref)
                _, fds = _rc_simulate_assembly(
                    workspace, hb, hc, order.host_end_id, {t.end_id: tc}, cand.topology, report_board_id=t.board_id,
                )
                if fds:
                    raise RecheckErrorV2(f"备选方案 #{sol.rank} 未通过独立安全仿真: {fds[0].code}")
        else:
            _, fds, overflow = _rc_verify_y_branch_combos(
                workspace, order, by_end_req, cand.topology, max_combos=max_y_branch_combos,
            )
            if overflow is not None or fds:
                raise RecheckErrorV2(f"备选方案 #{sol.rank} 未通过 Y 分支联合安全仿真")
        _rc_verify_action_list(sec_stock, cand, sol, order)
        _rc_verify_solution_fields(order, sec_stock, sol)
        if not req_board_ids.issubset(set(sol.compatible_boards)) or (req_board_ids & set(sol.incompatible_boards)):
            raise RecheckErrorV2(f"备选方案 #{sol.rank} 兼容板卡声明与必选目标冲突")
        if sol.dual_certificate is not None:
            _rc_verify_dual_certificate(
                workspace, order, sec_stock, cand.topology, required_targets, sol.dual_certificate,
            )


def _rc_apply_pair_assignment(
    stock: HarnessTopologyV2, host_end: str, target_end: str, chosen: dict[str, tuple[str | None, str | None]],
) -> HarnessTopologyV2:
    new_wires = []
    for cond in stock.conductors:
        pair = chosen.get(cond.conductor_id)
        if pair is None:
            new_wires.append(cond)
            continue
        ca, cb = pair
        changed = False
        new_terms = []
        for t in cond.terminals:
            dst = ca if t.end_id == host_end else (cb if t.end_id == target_end else ...)
            if dst is ...:
                new_terms.append(t)
            elif dst is None:
                if t.parked:
                    new_terms.append(t)
                else:
                    changed = True
                    new_terms.append(TerminalRef(t.end_id, t.cavity_id, t.connector_ref, t.crimp_part, True))
            elif not t.parked and t.cavity_id == dst:
                new_terms.append(t)
            else:
                changed = True
                new_terms.append(TerminalRef(t.end_id, dst, t.connector_ref, t.crimp_part, False))
        new_wires.append(cond.with_terminals(tuple(new_terms)) if changed else cond)
    return HarnessTopologyV2(
        stock.harness_id, stock.ends, tuple(new_wires), stock.source,
        "unmeasured", stock.stock_qty, stock.unit_cost_cents, stock.schema,
    )


def _rc_refute_false_optimality(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    required_targets: Sequence[TargetSpec],
    primary: SolveSolutionV2,
    *,
    node_budget: int = _DEFAULT_OPT_REFUTE_BUDGET,
) -> None:
    """Bounded independent B&B search for a strictly better legal counterexample."""
    if primary.total_cost == 0 and primary.moved_terminals == 0 and primary.action_tier == 0:
        return
    if _is_y_branch_topology(stock, required_targets):
        return
    if any(len({t.end_id for t in c.terminals}) != len(c.terminals) for c in stock.conductors):
        return

    catalog = workspace.connector_catalog_map()
    host_end = order.host_end_id
    target_end = next(iter({t.end_id for t in required_targets}))
    host_conn = workspace.get_board(order.host_board_id).get_connector(order.host_connector_ref)
    target_conns = [workspace.get_board(t.board_id).get_connector(t.connector_ref) for t in required_targets]
    host_spec = catalog.get(host_conn.part_number)
    target_specs = tuple(catalog.get(tc.part_number) for tc in target_conns)
    by_end_conns = {target_end: target_conns}

    move_a = host_end in order.movable_ends
    move_b = target_end in order.movable_ends
    locked_a, forb_a = _rc_end_locks(
        workspace, order, stock, host_conn, target_conns, host_end, is_host_end=True, catalog=catalog
    )
    locked_b, forb_b = _rc_end_locks(
        workspace, order, stock, host_conn, target_conns, target_end, is_host_end=False, catalog=catalog
    )
    empty_a = order.empty_locks_for_end(host_end)
    empty_b = order.empty_locks_for_end(target_end)
    all_a = _rc_connector_cavities(host_conn, catalog)
    cav_sets_b = [_rc_connector_cavities(tc, catalog) for tc in target_conns]
    common_b = set.intersection(*(set(cs) for cs in cav_sets_b))
    all_b = tuple(c for c in cav_sets_b[0] if c in common_b)

    h_cmap = host_spec.cavity_map() if host_spec else {}
    t_cmaps = [sp.cavity_map() if sp else {} for sp in target_specs]

    def _cap_a(cav: str) -> int:
        return h_cmap[cav].max_crimps if cav in h_cmap else 1

    def _cap_b(cav: str) -> int:
        caps = [cm[cav].max_crimps for cm in t_cmaps if cav in cm]
        return min(caps) if caps else 1

    conductors = [
        c for c in stock.conductors
        if (c.is_floating and not c.terminals[0].parked)
        or (any(t.end_id == host_end and not t.parked for t in c.terminals)
            and any(t.end_id == target_end and not t.parked for t in c.terminals))
    ]
    prefer_cost = order.cost_model.objective in ("min_cost", "prefer_reuse")
    primary_parks = sum(1 for m in primary.moves if m.action == "park")
    primary_steps = primary.moved_terminals + primary_parks

    domains: list[list[tuple[str | None, str | None, int, int, int, int]]] = []
    pair_cache: dict[tuple[str, str, int], bool] = {}
    for cond in conductors:
        a0 = next((t.cavity_id for t in cond.terminals if t.end_id == host_end and not t.parked), None)
        b0 = next((t.cavity_id for t in cond.terminals if t.end_id == target_end and not t.parked), None)
        lock_a_w = a0 is None or not move_a or cond.conductor_id in locked_a
        lock_b_w = b0 is None or not move_b or cond.conductor_id in locked_b
        ca = _rc_move_cost(order, cond, host_end)
        cb = _rc_move_cost(order, cond, target_end)

        def _span_valid(eid: str, src: str | None, dst: str | None) -> bool:
            if src is None or dst is None or src == dst or (order.max_cavity_span is None and cond.max_cavity_span is None):
                return True
            try:
                _rc_check_move_span(order, cond, eid, src, dst, host_conn, by_end_conns, stock, catalog)
                return True
            except RecheckErrorV2:
                return False

        cand_a = () if (lock_a_w and a0 in empty_a) else (
            (a0,) if lock_a_w else tuple(
                a for a in all_a if a not in empty_a and (a == a0 or (a not in forb_a and _span_valid(host_end, a0, a)))
            )
        )
        cand_b = () if (lock_b_w and b0 in empty_b) else (
            (b0,) if lock_b_w else tuple(
                b for b in all_b if b not in empty_b and (b == b0 or (b not in forb_b and _span_valid(target_end, b0, b)))
            )
        )
        opts: list[tuple[str | None, str | None, int, int, int, int]] = []
        awg = cond.awg
        for a in cand_a:
            if a is not None and _cap_a(a) <= 0:
                continue
            hp = host_conn.pin_by_cavity(a) if a is not None else None
            for b in cand_b:
                if b is not None and _cap_b(b) <= 0:
                    continue
                if cond.is_floating:
                    slot = a if a is not None else b
                    conns = (host_conn,) if a is not None else target_conns
                    if slot is None or not _rc_spare_slot(cond, slot, conns, catalog):
                        continue
                elif hp is None or b is None:
                    continue
                else:
                    ck = (a, b, awg)
                    ok = pair_cache.get(ck)
                    if ok is None:
                        ok = _rc_pair_ok(hp, target_conns, b, cond, host_spec, catalog)
                        pair_cache[ck] = ok
                    if not ok:
                        continue
                ma = 0 if a == a0 else 1
                mb = 0 if b == b0 else 1
                opts.append((a, b, ma * ca + mb * cb, ma, mb, ma + mb))
        if order.allow_park_wire and move_b and not lock_b_w:
            for a in cand_a:
                if a is not None and (_cap_a(a) <= 0 or host_conn.pin_by_cavity(a) is None):
                    continue
                ma = 0 if a == a0 else 1
                opts.append((a, None, order.cost_model.park_wire_cost + ma * ca, ma, 0, ma + 1))
        if order.allow_park_wire and move_a and not lock_a_w:
            for b in cand_b:
                # Fixed stock may occupy a spare cavity absent from the board pin table.
                if b is not None and not lock_b_w and any(tc.pin_by_cavity(b) is None for tc in target_conns):
                    continue
                mb = int(b != b0)
                opts.append((None, b, order.cost_model.park_wire_cost + mb * cb, 0, mb, mb + 1))
        if not opts:
            return
        if prefer_cost:
            opts.sort(key=lambda x: (x[2], x[3] + x[4], x[0] or "", x[1] or ""))
        else:
            opts.sort(key=lambda x: (x[5], x[2], x[0] or "", x[1] or ""))
        domains.append(opts)

    order_idx = sorted(
        range(len(conductors)),
        key=lambda i: (len(domains[i]), -max(o[2] for o in domains[i]), conductors[i].conductor_id),
    )
    ordered_conds = [conductors[i] for i in order_idx]
    ordered_domains = [domains[i] for i in order_idx]
    n = len(ordered_conds)

    min_cost_suf = [0] * (n + 1)
    min_move_suf = [0] * (n + 1)
    min_step_suf = [0] * (n + 1)
    for i in range(n - 1, -1, -1):
        min_cost_suf[i] = min_cost_suf[i + 1] + min(o[2] for o in ordered_domains[i])
        min_move_suf[i] = min_move_suf[i + 1] + min(o[3] + o[4] for o in ordered_domains[i])
        min_step_suf[i] = min_step_suf[i + 1] + min(o[5] for o in ordered_domains[i])

    max_total = order.max_moved
    max_a = order.max_moved_for_end(host_end)
    max_b = order.max_moved_for_end(target_end)
    used_a: dict[str, int] = defaultdict(int)
    used_b: dict[str, int] = defaultdict(int)
    chosen: dict[str, tuple[str | None, str | None]] = {}
    nodes = 0

    def _strictly_better_lb(cost_lb: int, step_lb: int, ma: int, mb: int, steps: int) -> bool:
        # Even with additions enabled, a legal stock-only witness refutes the claim.
        if order.cost_model.objective == "prefer_reuse":
            if steps > ma + mb:
                tier = 4
            elif ma or mb:
                tier = 3 if ma and mb else 2
            else:
                tier = _rc_expected_action_tier(order, stock.harness_id, ())
            return (tier, cost_lb, ma + mb) < (primary.action_tier, primary.total_cost, primary.moved_terminals)
        if prefer_cost:
            return cost_lb < primary.total_cost
        return (step_lb, cost_lb) < (primary_steps, primary.total_cost)

    def _dfs(pos: int, cur_cost: int, cur_ma: int, cur_mb: int, cur_steps: int) -> None:
        nonlocal nodes
        if nodes >= node_budget:
            return
        nodes += 1
        cur_moves = cur_ma + cur_mb
        if max_total is not None and cur_moves + min_move_suf[pos] > max_total:
            return
        if max_a is not None and cur_ma > max_a:
            return
        if max_b is not None and cur_mb > max_b:
            return
        if not _strictly_better_lb(cur_cost + min_cost_suf[pos], cur_steps + min_step_suf[pos], cur_ma, cur_mb, cur_steps):
            return
        if pos == n:
            cand_topo = _rc_apply_pair_assignment(stock, host_end, target_end, chosen)
            for t in required_targets:
                hb = t.host_board_id or order.host_board_id
                hc = t.host_connector_ref or order.host_connector_ref
                tc = workspace.get_board(t.board_id).get_connector(t.connector_ref)
                _, fds = _rc_simulate_assembly(
                    workspace, hb, hc, host_end, {t.end_id: tc}, cand_topo, report_board_id=t.board_id,
                )
                if fds:
                    return
            expected_verdict = "REPIN" if (cur_moves > 0 or cur_steps > 0) else "PASS"
            try:
                ver_moves, ver_cost = _rc_verify_moves_locks_cost(
                    workspace, order, stock, cand_topo, required_targets,
                    cur_moves, cur_cost, expected_verdict,
                )
            except RecheckErrorV2:
                return
            if _strictly_better_lb(ver_cost, cur_steps, cur_ma, cur_mb, cur_steps):
                raise OptimalityRefutedError(
                    f"虚假最优性声明被拦截: 独立复核找到更优可行方案 "
                    f"(cost={ver_cost}, moved={ver_moves} 优于宣称 cost={primary.total_cost}, moved={primary.moved_terminals})"
                )
            return
        cond = ordered_conds[pos]
        for a, b, cost, ma, mb, steps in ordered_domains[pos]:
            if nodes >= node_budget:
                break
            if a is not None and used_a[a] >= _cap_a(a):
                continue
            if b is not None and used_b[b] >= _cap_b(b):
                continue
            if a is not None:
                used_a[a] += 1
            if b is not None:
                used_b[b] += 1
            chosen[cond.conductor_id] = (a, b)
            _dfs(pos + 1, cur_cost + cost, cur_ma + ma, cur_mb + mb, cur_steps + steps)
            del chosen[cond.conductor_id]
            if b is not None:
                used_b[b] -= 1
            if a is not None:
                used_a[a] -= 1

    _dfs(0, 0, 0, 0, 0)


def _rc_compute_optimality_status(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    primary: SolveSolutionV2,
    dual_verified: bool | None,
) -> tuple[bool | None, str]:
    """Return (optimality_verified, proof_scope) clearly separating feasibility from optimality."""
    ids = order.candidate_harnesses or tuple(h.harness_id for h in workspace.inventory)
    if dual_verified is True and (
        len(ids) == 1 or (primary.total_cost == 0 and primary.moved_terminals == 0 and primary.action_tier == 0)
    ):
        return True, "optimal_certified"
    return None, "feasible_only"
