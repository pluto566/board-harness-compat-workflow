"""L3 multi-end Y-branch matching and exact Branch-and-Bound solver."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

from ..contracts import BoardConnectorV2, HarnessTopologyV2, SolveSolutionV2, TargetSpec, WorkOrderV2, WorkspaceEvidenceV2
from .cavity_span import cavity_within_span, effective_cavity_span_limit
from .common import (
    DEFAULT_MAX_Y_BRANCH_COMBOS, _apply_single_end_assignment, _assembly_findings_for_targets,
    _cavity_max_crimps_multi, _cavity_max_crimps_single, _check_move_limits, _compatible_across_targets,
    _compute_end_locks, _connector_cavities, _make_solution, build_moves_and_cycles, move_cost_for_conductor,
)
from .matching import min_cost_bipartite_matching
from .l1_bipartite import _build_l1_bipartite, _spare_fits
from .l2_flow import _apply_dual_end_assignment
from .l3_pruning import precompute_l3_pruning_tables
from .mechanical import check_mechanical_mating

DEFAULT_L3_NODE_BUDGET = 50000


@dataclass(frozen=True)
class L3SearchOutcome:
    """Result of bounded Branch-and-Bound search with exact node-budget accounting."""

    solutions: list[SolveSolutionV2]
    budget_exhausted: bool
    nodes_visited: int
    node_budget: int


def _solve_l3_y_branch(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    host_conn: BoardConnectorV2,
    required_targets: Sequence[TargetSpec],
    *,
    is_primary_requested: bool,
    max_y_branch_combos: int = DEFAULT_MAX_Y_BRANCH_COMBOS,
) -> list[SolveSolutionV2]:
    """Solve multi-end / Y-branch harness by per-end exact L1 matching + joint verification."""
    # Per-target L1 fixes the host. Leave host evacuation to joint Y search.
    empty_host = order.empty_locks_for_end(order.host_end_id)
    if any(t.end_id == order.host_end_id and not t.parked and t.cavity_id in empty_host
           for c in stock.conductors for t in c.terminals):
        return []
    catalog = workspace.connector_catalog_map()
    by_end: dict[str, list[TargetSpec]] = defaultdict(list)
    for t in required_targets:
        by_end[t.end_id].append(t)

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
            workspace, order, stock, host_conn, t_conns, end_id, is_host_movable=False,
        )
        m_res = min_cost_bipartite_matching(len(conductors), len(right_labels), edges, canonical_lex=True)
        if not m_res.feasible or m_res.assignment is None:
            return []
        cav_map = {conductors[u].conductor_id: right_idx_to_cav[v] for u, v in enumerate(m_res.assignment)}
        current_topo = _apply_single_end_assignment(current_topo, end_id, cav_map)

    moves, cyc, total_cost = build_moves_and_cycles(stock, current_topo, order)
    if not _check_move_limits(order, moves):
        return []
    if _assembly_findings_for_targets(
        workspace, order, current_topo, required_targets, max_y_branch_combos=max_y_branch_combos
    ):
        return []

    return [
        _make_solution(
            workspace=workspace, order=order, stock=stock, new_topo=current_topo,
            moves=moves, cycle_complexity=cyc, total_cost=total_cost,
            required_targets=required_targets, is_primary_requested=is_primary_requested,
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
    node_budget: int = DEFAULT_L3_NODE_BUDGET,
) -> L3SearchOutcome:
    """Exact Branch-and-Bound for twisted-pair coupling, dual-end non-block, and dual budgets."""
    if not isinstance(node_budget, int) or isinstance(node_budget, bool) or node_budget < 1:
        raise ValueError(f"node_budget 必须为 >= 1 的整数，收到 {node_budget!r}")
    catalog = workspace.connector_catalog_map()
    host_end = order.host_end_id
    move_a = host_end in order.movable_ends
    move_b = target_end in order.movable_ends
    host_spec = catalog.get(host_conn.part_number)

    locked_a, forbidden_a = _compute_end_locks(
        workspace, order, stock, host_conn, target_conns, host_end, is_host_end=True, catalog=catalog
    )
    locked_b, forbidden_b = _compute_end_locks(
        workspace, order, stock, host_conn, target_conns, target_end, is_host_end=False, catalog=catalog
    )

    conductors = [
        c for c in stock.conductors
        if (c.is_floating and not c.terminals[0].parked)
        or (any(t.end_id == host_end and not t.parked for t in c.terminals)
            and any(t.end_id == target_end and not t.parked for t in c.terminals))
    ]
    all_a = _connector_cavities(host_conn, catalog)
    cav_sets_b = [_connector_cavities(tc, catalog) for tc in target_conns]
    common_b = set(cav_sets_b[0])
    for cs in cav_sets_b[1:]:
        common_b &= set(cs)
    all_b = tuple(c for c in cav_sets_b[0] if c in common_b)
    empty_a = order.empty_locks_for_end(host_end)
    empty_b = order.empty_locks_for_end(target_end)

    host_cav_specs = host_spec.cavity_map() if host_spec is not None else {}
    target_specs = tuple(catalog.get(tc.part_number) for tc in target_conns)
    target_cav_specs_list = [(sp.cavity_map() if sp is not None else {}) for sp in target_specs]
    orig_cavs_a = {t.cavity_id for c in conductors for t in c.terminals if t.end_id == host_end and not t.parked}
    orig_cavs_b = {t.cavity_id for c in conductors for t in c.terminals if t.end_id == target_end and not t.parked}
    a_cavs = list(dict.fromkeys((*all_a, *orig_cavs_a)))
    b_cavs = list(dict.fromkeys((*all_b, *orig_cavs_b)))
    a_to_idx = {c: i for i, c in enumerate(a_cavs)}
    b_to_idx = {c: i for i, c in enumerate(b_cavs)}
    max_crimps_a = {a: _cavity_max_crimps_single(a, host_cav_specs) for a in a_cavs}
    max_crimps_b = {b: _cavity_max_crimps_multi(b, target_cav_specs_list) for b in b_cavs}
    rem_a = [max_crimps_a[a] for a in a_cavs]
    rem_b = [max_crimps_b[b] for b in b_cavs]

    prefer_cost = order.cost_model.objective in ("min_cost", "prefer_reuse")
    compat_cache: dict[tuple[str, str, int], bool] = {}

    domains: list[list[tuple[str | None, str | None, int, int, int, int]]] = []
    for cond in conductors:
        a0 = next((t.cavity_id for t in cond.terminals if t.end_id == host_end and not t.parked), None)
        b0 = next((t.cavity_id for t in cond.terminals if t.end_id == target_end and not t.parked), None)
        lock_a_w = a0 is None or not move_a or cond.conductor_id in locked_a
        lock_b_w = b0 is None or not move_b or cond.conductor_id in locked_b
        ca = move_cost_for_conductor(order.cost_model, cond, host_end)
        cb = move_cost_for_conductor(order.cost_model, cond, target_end)

        eff_limit = effective_cavity_span_limit(cond, order)
        cand_a = () if (lock_a_w and a0 in empty_a) else (
            (a0,) if lock_a_w else tuple(
                a for a in all_a
                if a not in empty_a
                and (a == a0 or (a not in forbidden_a and (eff_limit is None or cavity_within_span(a0, a, (host_spec,), all_a, eff_limit))))
            )
        )
        cand_b = () if (lock_b_w and b0 in empty_b) else (
            (b0,) if lock_b_w else tuple(
                b for b in all_b
                if b not in empty_b
                and (b == b0 or (b not in forbidden_b and (eff_limit is None or cavity_within_span(b0, b, target_specs, all_b, eff_limit))))
            )
        )
        opts: list[tuple[str | None, str | None, int, int, int, int]] = []
        awg = cond.awg
        for a in cand_a:
            if a is not None and max_crimps_a.get(a, 1) <= 0:
                continue
            hp = host_conn.pin_by_cavity(a) if a is not None else None
            for b in cand_b:
                if b is not None and max_crimps_b.get(b, 1) <= 0:
                    continue
                if cond.is_floating:
                    slot = a if a is not None else b
                    specs = (host_spec,) if a is not None else target_specs
                    if slot is None or not _spare_fits(cond, slot, specs):
                        continue
                elif hp is None or b is None:
                    continue
                else:
                    ck = (a, b, awg)
                    ok = compat_cache.get(ck)
                    if ok is None:
                        ok = _compatible_across_targets(hp, target_conns, b, cond, host_spec, catalog)
                        compat_cache[ck] = ok
                    if not ok:
                        continue
                ma = 0 if a == a0 else 1
                mb = 0 if b == b0 else 1
                opts.append((a, b, ma * ca + mb * cb, ma, mb, ma + mb))
        if order.allow_park_wire and move_b and not lock_b_w:
            for a in cand_a:
                if a is not None and (max_crimps_a.get(a, 1) <= 0 or host_conn.pin_by_cavity(a) is None):
                    continue
                moved = 0 if a == a0 else 1
                opts.append((a, None, order.cost_model.park_wire_cost + moved * ca, moved, 0, moved + 1))
        if order.allow_park_wire and move_a and not lock_a_w:
            for b in cand_b:
                if b is not None and (max_crimps_b.get(b, 1) <= 0 or (not lock_b_w and any(tc.pin_by_cavity(b) is None for tc in target_conns))):
                    continue
                moved = int(b != b0)
                opts.append((None, b, order.cost_model.park_wire_cost + moved * cb, 0, moved, moved + 1))
        if not opts:
            return L3SearchOutcome(solutions=[], budget_exhausted=False, nodes_visited=0, node_budget=node_budget)
        if prefer_cost:
            opts.sort(key=lambda x: (x[2], x[3] + x[4], x[0] or "", x[1] or ""))
        else:
            opts.sort(key=lambda x: (x[5], x[2], x[0] or "", x[1] or ""))
        domains.append(opts)

    order_idx = sorted(range(len(conductors)), key=lambda idx: (len(domains[idx]), conductors[idx].conductor_id))
    ordered_conds = [conductors[i] for i in order_idx]
    ordered_domains = [domains[i] for i in order_idx]
    n = len(ordered_conds)

    harness_has_tp, a_dp, b_dps, dp_min_wires, b_req_mask, all_req_mask, tc_req_masks = precompute_l3_pruning_tables(
        stock, host_conn, target_conns, a_cavs, b_cavs,
    )
    ndp = len(dp_min_wires)

    grp_to_id: dict[str, int] = {}
    cond_grp: list[int] = []
    for cond in ordered_conds:
        tp = cond.twisted_pair_group
        if tp is None:
            cond_grp.append(0)
        else:
            gid = grp_to_id.get(tp)
            if gid is None:
                gid = len(grp_to_id) + 1
                grp_to_id[tp] = gid
            cond_grp.append(gid)
    num_grps = len(grp_to_id) + 1

    # Encode options with dense integer indices, diff-pair indices, and required-net bitmasks.
    int_domains: list[list[tuple[int, int, int, int, int, int, tuple[int, ...], int]]] = []
    has_bridge_opt: list[bool] = []
    for pos in range(n):
        enc: list[tuple[int, int, int, int, int, int, tuple[int, ...], int]] = []
        any_b = False
        for a, b, cost, ma, mb, steps in ordered_domains[pos]:
            ai = -1 if a is None else a_to_idx[a]
            bi = -1 if b is None else b_to_idx[b]
            if ai >= 0 and bi >= 0:
                any_b = True
                ad = a_dp[ai]
                bds = b_dps[bi]
                dps = (ad, *bds) if ad >= 0 else bds
                rm = b_req_mask[bi]
            else:
                dps = ()
                rm = 0
            enc.append((ai, bi, cost, ma, mb, steps, dps, rm))
        int_domains.append(enc)
        has_bridge_opt.append(any_b)

    min_cost_suffix = [0] * (n + 1)
    min_move_suffix = [0] * (n + 1)
    min_step_suffix = [0] * (n + 1)
    rem_req_mask = [0] * (n + 1)
    rem_bridge = [0] * (n + 1)
    rem_grp_cnt: list[list[int]] = [[0] * num_grps for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        dom = int_domains[i]
        min_cost_suffix[i] = min_cost_suffix[i + 1] + min(o[2] for o in dom)
        min_move_suffix[i] = min_move_suffix[i + 1] + min(o[3] + o[4] for o in dom)
        min_step_suffix[i] = min_step_suffix[i + 1] + min(o[5] for o in dom)
        rm = rem_req_mask[i + 1]
        for o in dom:
            rm |= o[7]
        rem_req_mask[i] = rm
        rem_bridge[i] = rem_bridge[i + 1] + (1 if has_bridge_opt[i] else 0)
        row = list(rem_grp_cnt[i + 1])
        if has_bridge_opt[i]:
            row[cond_grp[i]] += 1
        rem_grp_cnt[i] = row

    max_total_moves = order.max_moved
    max_a_moves = order.max_moved_for_end(host_end)
    max_b_moves = order.max_moved_for_end(target_end)
    target_conn_ref = required_targets[0].connector_ref
    host_conn_ref = order.host_connector_ref
    cond_ids = [c.conductor_id for c in ordered_conds]

    best_key: tuple[int, int] | None = None
    best_assign_idx: list[tuple[int, int]] | None = None
    chosen_idx: list[tuple[int, int]] = [(-1, -1)] * n
    dp_cnt = [0] * ndp
    dp_grp = [-1] * ndp
    nodes_visited = 0
    budget_exhausted = False

    def _dp_ok(dps: tuple[int, ...], g: int, cur_pos: int) -> bool:
        rem_g = rem_grp_cnt[cur_pos][g]
        for d in dps:
            cnt = dp_cnt[d]
            req = dp_min_wires[d]
            if cnt == 0:
                if req >= 2:
                    if g == 0 and harness_has_tp:
                        return False
                    if g > 0 and rem_g < req:
                        return False
            else:
                pg = dp_grp[d]
                if (harness_has_tp or pg > 0 or g > 0) and (pg == 0 or g == 0 or pg != g):
                    return False
                if req >= 2 and g > 0 and cnt + rem_g < req:
                    return False
        return True

    def _dfs(pos: int, cur_cost: int, cur_ma: int, cur_mb: int, cur_steps: int, cov_mask: int) -> None:
        nonlocal best_key, best_assign_idx, nodes_visited, budget_exhausted
        if nodes_visited >= node_budget:
            budget_exhausted = True
            return
        nodes_visited += 1

        cur_moves = cur_ma + cur_mb
        if max_total_moves is not None and cur_moves + min_move_suffix[pos] > max_total_moves:
            return
        if max_a_moves is not None and cur_ma > max_a_moves:
            return
        if max_b_moves is not None and cur_mb > max_b_moves:
            return
        if (cov_mask | rem_req_mask[pos]) != all_req_mask:
            return
        if cov_mask != all_req_mask:
            missing = all_req_mask & ~cov_mask
            rb = rem_bridge[pos]
            for tm in tc_req_masks:
                if (missing & tm).bit_count() > rb:
                    return

        if best_key is not None:
            lb = (
                (cur_cost + min_cost_suffix[pos], cur_moves + min_move_suffix[pos])
                if prefer_cost
                else (cur_steps + min_step_suffix[pos], cur_cost + min_cost_suffix[pos])
            )
            if lb >= best_key:
                return
            if pos < n:
                # Forward-checking tighter lower bound on primary objective (exact & admissible).
                dyn = 0
                bk0 = best_key[0]
                base_p = cur_cost if prefer_cost else cur_steps
                for j in range(pos, n):
                    jg = cond_grp[j]
                    found_p = -1
                    for ja, jb, jcost, _, _, jsteps, jdps, _ in int_domains[j]:
                        if (ja >= 0 and rem_a[ja] <= 0) or (jb >= 0 and rem_b[jb] <= 0):
                            continue
                        if jdps and not _dp_ok(jdps, jg, pos):
                            continue
                        found_p = jcost if prefer_cost else jsteps
                        break
                    if found_p < 0:
                        return
                    dyn += found_p
                    if base_p + dyn > bk0:
                        return
                if base_p + dyn == bk0:
                    sec = (cur_moves + min_move_suffix[pos]) if prefer_cost else (cur_cost + min_cost_suffix[pos])
                    if sec >= best_key[1]:
                        return

        if pos == n:
            key = (cur_cost, cur_moves) if prefer_cost else (cur_steps, cur_cost)
            if best_key is not None and key >= best_key:
                return
            wire_map = {
                cond_ids[k]: (None if chosen_idx[k][0] < 0 else a_cavs[chosen_idx[k][0]],
                              None if chosen_idx[k][1] < 0 else b_cavs[chosen_idx[k][1]])
                for k in range(n)
            }
            topo = _apply_dual_end_assignment(stock, host_end, target_end, host_conn_ref, target_conn_ref, wire_map, [])
            if _assembly_findings_for_targets(workspace, order, topo, required_targets):
                return
            best_key = key
            best_assign_idx = list(chosen_idx)
            return

        g = cond_grp[pos]
        next_pos = pos + 1
        for ai, bi, cost, ma, mb, steps, dps, rm in int_domains[pos]:
            if budget_exhausted:
                break
            if (ai >= 0 and rem_a[ai] <= 0) or (bi >= 0 and rem_b[bi] <= 0):
                continue
            if dps and not _dp_ok(dps, g, pos):
                continue
            if ai >= 0:
                rem_a[ai] -= 1
            if bi >= 0:
                rem_b[bi] -= 1
            if dps:
                for d in dps:
                    if dp_cnt[d] == 0:
                        dp_grp[d] = g
                    dp_cnt[d] += 1
            chosen_idx[pos] = (ai, bi)
            _dfs(next_pos, cur_cost + cost, cur_ma + ma, cur_mb + mb, cur_steps + steps, cov_mask | rm)
            if dps:
                for d in dps:
                    dp_cnt[d] -= 1
                    if dp_cnt[d] == 0:
                        dp_grp[d] = -1
            if bi >= 0:
                rem_b[bi] += 1
            if ai >= 0:
                rem_a[ai] += 1
            if budget_exhausted:
                break

    _dfs(0, 0, 0, 0, 0, 0)
    if best_assign_idx is None:
        return L3SearchOutcome(solutions=[], budget_exhausted=budget_exhausted, nodes_visited=nodes_visited, node_budget=node_budget)

    best_assign = {
        cond_ids[k]: (None if best_assign_idx[k][0] < 0 else a_cavs[best_assign_idx[k][0]],
                      None if best_assign_idx[k][1] < 0 else b_cavs[best_assign_idx[k][1]])
        for k in range(n)
    }
    new_topo = _apply_dual_end_assignment(stock, host_end, target_end, host_conn_ref, target_conn_ref, best_assign, [])
    moves, cyc, total_cost = build_moves_and_cycles(stock, new_topo, order)
    sol = _make_solution(
        workspace=workspace, order=order, stock=stock, new_topo=new_topo,
        moves=moves, cycle_complexity=cyc, total_cost=total_cost,
        required_targets=required_targets, is_primary_requested=is_primary_requested,
    )
    return L3SearchOutcome(solutions=[sol], budget_exhausted=budget_exhausted, nodes_visited=nodes_visited, node_budget=node_budget)
