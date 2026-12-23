"""Tiered deterministic harness compatibility and repinning solver orchestrator (L1/L2/L3)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from ..contracts import (
    ACTION_TIER_ADD_OR_PARK_WIRE,
    ACTION_TIER_REPIN_BOTH,
    ACTION_TIER_SELECT_STOCK,
    BoardConnectorV2,
    CompatibilityFinding,
    HarnessTopologyV2,
    SolveResultV2,
    SolveSolutionV2,
    TargetSpec,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from ..io_utils import IssueV2, json_bytes, sha256_bytes
from .common import (
    DEFAULT_MAX_Y_BRANCH_COMBOS,
    SolverBackend,
    YBranchComboLimitExceeded,
    build_moves_and_cycles,
    get_backend,
    move_cost_for_conductor,
    register_backend,
)
from .diagnostics import InconclusiveHallWitness, diagnose_unsat
from .electrical import (
    check_mechanical_mating,
    evaluate_wiring_hazards,
)
from .l1_bipartite import _solve_l1_single_end
from .l2_flow import _solve_l2_dual_or_flow
from .l3_bnb import DEFAULT_L3_NODE_BUDGET, _solve_l3_constrained_bnb, _solve_l3_y_branch
from .order_checks import _unverified_electrical_inputs, _validate_order_inputs
from .order_matrix import _build_order_matrix
from .y_search import search_y_witness


def _solution_sort_key(sol: SolveSolutionV2, objective: str) -> tuple[Any, ...]:
    assign_key = tuple(
        (c.conductor_id, tuple((t.end_id, t.cavity_id, t.parked) for t in c.terminals))
        for c in sol.candidate.topology.conductors
    )
    if objective == "min_cost":
        return (
            0 if sol.moved_terminals == 0 and sol.action_tier <= ACTION_TIER_SELECT_STOCK else 1,
            sol.total_cost, sol.moved_terminals, sol.cycle_complexity, sol.harness_id, assign_key,
        )
    if objective == "prefer_reuse":
        return (sol.action_tier, sol.total_cost, sol.moved_terminals, sol.cycle_complexity, sol.harness_id, assign_key)
    # min_moves / min_risk default
    return (
        0 if sol.moved_terminals == 0 and sol.action_tier <= ACTION_TIER_SELECT_STOCK else 1,
        sol.moved_terminals, sol.action_tier, sol.total_cost, sol.cycle_complexity, sol.harness_id, assign_key,
    )


class StdlibExactBackend:
    """Zero-dependency pure-Python exact tiered solver (L1/L2/L3)."""

    name = "stdlib_exact"

    def solve(
        self,
        workspace: WorkspaceEvidenceV2,
        order: WorkOrderV2,
        *,
        l3_node_budget: int = DEFAULT_L3_NODE_BUDGET,
        max_y_branch_combos: int = DEFAULT_MAX_Y_BRANCH_COMBOS,
    ) -> SolveResultV2:
        if not isinstance(l3_node_budget, int) or isinstance(l3_node_budget, bool) or l3_node_budget < 1:
            raise ValueError(f"l3_node_budget 必须为 >= 1 的整数，收到 {l3_node_budget!r}")
        if (
            not isinstance(max_y_branch_combos, int)
            or isinstance(max_y_branch_combos, bool)
            or max_y_branch_combos < 1
        ):
            raise ValueError(f"max_y_branch_combos 必须为 >= 1 的整数，收到 {max_y_branch_combos!r}")
        issues, harnesses, required_targets = _validate_order_inputs(workspace, order)
        if issues:
            return SolveResultV2(
                verdict="NEEDS_CONFIRMATION",
                snapshot_id=workspace.snapshot_id,
                order_id=order.order_id,
                solver_backend=self.name,
                solver_level="L1",
                issues=tuple(issues),
                optimality_proven=False,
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
        unknown_specs: list[IssueV2] = []
        any_budget_exhausted = False
        any_heuristic_path = False
        budget_exhausted_harnesses: list[str] = []
        y_combo_overflow: YBranchComboLimitExceeded | None = None
        l3_add_wire_unsupported = False
        y_add_wire_blocked = False

        def _run_l3_bnb(
            stock_item: HarnessTopologyV2,
            t_conns: list[BoardConnectorV2],
            t_end: str,
            *,
            is_primary_req: bool,
            search_order: WorkOrderV2 = order,
        ) -> None:
            nonlocal used_level, any_budget_exhausted, l3_add_wire_unsupported
            used_level = "L3"
            if search_order.allow_add_wire:
                l3_add_wire_unsupported = True
            outcome = _solve_l3_constrained_bnb(
                workspace, search_order, stock_item, host_conn, t_conns, required_targets, t_end,
                is_primary_requested=is_primary_req,
                node_budget=l3_node_budget,
            )
            all_solutions.extend(outcome.solutions)
            if outcome.budget_exhausted:
                any_budget_exhausted = True
                budget_exhausted_harnesses.append(stock_item.harness_id)

        electrically_checked = []
        for stock in harnesses:
            is_primary = (primary_requested_id is None) or (stock.harness_id == primary_requested_id)
            ends_map = stock.end_map()

            # Missing catalog data is not a proof of impossible mating, including on a Y branch.
            if order.host_end_id not in ends_map or any(t.end_id not in ends_map for t in required_targets):
                continue
            target_conns = [workspace.get_board(t.board_id).get_connector(t.connector_ref) for t in required_targets]
            mech = list(check_mechanical_mating(ends_map[order.host_end_id], host_conn, catalog))
            for t, tc in zip(required_targets, target_conns):
                mech.extend(check_mechanical_mating(ends_map[t.end_id], tc, catalog))
            if mech:
                mechanical_failures.extend(mech)
                unknown_specs.extend(IssueV2(f.code, f"{stock.harness_id}#{f.board_id}.{f.connector_ref}", f.message)
                                     for f in mech if f.unverified_spec)
                continue

            electrically_checked.append(stock)
            # Check Y-branch / multi-end topology (L3).
            is_y_branch = len(target_ends) > 1 or len(stock.ends) > 2 or any(c.is_branch for c in stock.conductors)
            if is_y_branch:
                used_level = "L3"
                any_heuristic_path = True
                if order.allow_add_wire:
                    y_add_wire_blocked = True
                try:
                    sols = _solve_l3_y_branch(
                        workspace,
                        order,
                        stock,
                        host_conn,
                        required_targets,
                        is_primary_requested=is_primary,
                        max_y_branch_combos=max_y_branch_combos,
                    )
                    # Still search existing-stock Y-branch witnesses even when allow_add_wire is
                    # enabled: granting extra permissions must never hide a stock-only solution.
                    # If no stock-only witness exists, y_add_wire_blocked still downgrades below.
                    if not sols:
                        sols, exhausted = search_y_witness(
                            workspace, order, stock, host_conn, required_targets, is_primary=is_primary,
                            budget=l3_node_budget, max_combos=max_y_branch_combos,
                        )
                        if exhausted:
                            any_budget_exhausted = True
                            budget_exhausted_harnesses.append(stock.harness_id)
                except YBranchComboLimitExceeded as exc:
                    y_combo_overflow = exc
                    sols = []
                all_solutions.extend(sols)
                continue

            target_end = target_ends[0]
            start = len(all_solutions)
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
                elif escalate or order.allow_park_wire:
                    _run_l3_bnb(stock, target_conns, target_end, is_primary_req=is_primary)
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
                    _run_l3_bnb(stock, target_conns, target_end, is_primary_req=is_primary)

            # Flow minimizes additive cost. Under prefer_reuse a cheaper action
            # can lose to an entire lower tier, so explicitly test restricted domains.
            if order.cost_model.objective == "prefer_reuse" and len(all_solutions) > start:
                tier = all_solutions[start].action_tier
                domains = []
                if both_movable and tier >= ACTION_TIER_REPIN_BOTH:
                    domains.extend((frozenset({order.host_end_id}), frozenset({target_end})))
                if tier == ACTION_TIER_ADD_OR_PARK_WIRE:
                    domains.append(order.movable_ends)
                for ends in domains:
                    if ends == order.movable_ends and any(
                        s.action_tier < tier for s in all_solutions[start:]
                    ):
                        break
                    restricted = replace(order, movable_ends=ends, allow_add_wire=False, allow_park_wire=False)
                    better, escalate = _solve_l2_dual_or_flow(
                        workspace, restricted, stock, host_conn, target_conns, required_targets, target_end,
                        is_primary_requested=is_primary,
                    )
                    if better:
                        if used_level == "L1":
                            used_level = "L2"
                        all_solutions.extend(better)
                    elif escalate:
                        _run_l3_bnb(stock, target_conns, target_end, is_primary_req=is_primary, search_order=restricted)

        solved_ids = {sol.harness_id for sol in all_solutions}
        for stock in electrically_checked:
            if stock.harness_id not in solved_ids:
                unknown_specs.extend(_unverified_electrical_inputs(workspace, order, stock, required_targets))
        primary_stock = harnesses[0]
        pair_cache: dict[tuple[int, str, str, str, str, str, str], Any] = {}

        if all_solutions:
            all_solutions.sort(key=lambda s: _solution_sort_key(s, order.cost_model.objective))
            # Deduplicate identical topologies while preserving rank order.
            ranked: list[SolveSolutionV2] = []
            seen_sig: set[tuple[str, Any]] = set()
            for sol in all_solutions:
                sig = (
                    sol.harness_id,
                    tuple(
                        (c.conductor_id, tuple((t.end_id, t.cavity_id, t.parked) for t in c.terminals))
                        for c in sol.candidate.topology.conductors
                    ),
                )
                if sig in seen_sig:
                    continue
                seen_sig.add(sig)
                ranked.append(replace(sol, rank=len(ranked) + 1))
                if len(ranked) >= order.top_k:
                    break

            best = ranked[0]
            chosen_stock = workspace.get_harness(best.harness_id)
            before_hazards = evaluate_wiring_hazards(
                workspace, order, chosen_stock, state="before", _pair_cache=pair_cache
            )
            after_hazards = evaluate_wiring_hazards(
                workspace, order, best.candidate.topology, state="after", _pair_cache=pair_cache
            )
            matrix = _build_order_matrix(
                workspace, order, chosen_stock, best.candidate.topology, best, _pair_cache=pair_cache
            )
            compat_ids = tuple(dict.fromkeys(c.target_board_id for c in matrix if c.after_compatible))
            incompat_ids = tuple(dict.fromkeys(c.target_board_id for c in matrix if c.after_compatible is False))
            ranked[0] = replace(best, compatible_boards=compat_ids, incompatible_boards=incompat_ids)
            opt_cnt = max(
                total_alt_opt,
                sum(1 for s in all_solutions if s.total_cost == best.total_cost and s.moved_terminals == best.moved_terminals),
            )
            reason = ""
            if any_budget_exhausted:
                h_str = ", ".join(budget_exhausted_harnesses)
                reason = (
                    f"L3 搜索节点预算耗尽 (budget={l3_node_budget}, harnesses=[{h_str}])；"
                    "已返回经安全验证的可行解，但全局最优性尚未获数学证明 (optimality_proven=false)"
                )
            elif unknown_specs:
                reason = "部分库存或电气规格待确认，仅验证了当前可行方案，未证明全局最优。"
            elif any_heuristic_path:
                reason = (
                    "当前包含 Y 型多分支分端匹配启发式求解，"
                    "跨分支全局最优性尚未获数学证明 (optimality_proven=false)"
                )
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
                reason=reason,
                alternative_optima_count=opt_cnt,
                budget_exhausted=any_budget_exhausted,
                optimality_proven=not (any_budget_exhausted or any_heuristic_path or unknown_specs),
            )

        before_hazards = evaluate_wiring_hazards(
            workspace, order, primary_stock, state="before", _pair_cache=pair_cache
        )

        if any_budget_exhausted:
            matrix = _build_order_matrix(
                workspace, order, primary_stock, None, None,
                fallback_verdict="NEEDS_CONFIRMATION", _pair_cache=pair_cache,
            )
            h_str = ", ".join(budget_exhausted_harnesses)
            budget_reason = (
                f"L3 搜索节点预算耗尽 (budget={l3_node_budget}, harnesses=[{h_str}])，"
                "尚未找到可行解；结果未证明不可行，请提高节点预算或人工确认约束"
            )
            return SolveResultV2(
                verdict="NEEDS_CONFIRMATION",
                snapshot_id=workspace.snapshot_id,
                order_id=order.order_id,
                solver_backend=self.name,
                solver_level="L3",
                solutions=(),
                unsat_certificate=None,
                before_hazards=before_hazards,
                after_hazards=(),
                matrix=matrix,
                issues=(IssueV2("SOLVER_BUDGET_EXHAUSTED", f"{order.order_id}#solver", budget_reason), *unknown_specs),
                reason=budget_reason,
                budget_exhausted=True,
                optimality_proven=False,
            )

        def _l3_downgrade_result(code: str, msg: str) -> SolveResultV2:
            mat = _build_order_matrix(
                workspace, order, primary_stock, None, None,
                fallback_verdict="NEEDS_CONFIRMATION", _pair_cache=pair_cache,
            )
            return SolveResultV2(
                verdict="NEEDS_CONFIRMATION",
                snapshot_id=workspace.snapshot_id,
                order_id=order.order_id,
                solver_backend=self.name,
                solver_level="L3",
                solutions=(),
                before_hazards=before_hazards,
                matrix=mat,
                issues=(IssueV2(code, f"{order.order_id}#solver", msg), *unknown_specs),
                reason=msg,
                optimality_proven=False,
            )

        if y_combo_overflow is not None:
            return _l3_downgrade_result("Y_BRANCH_COMBO_LIMIT_EXCEEDED", str(y_combo_overflow))

        if l3_add_wire_unsupported or y_add_wire_blocked:
            add_msg = (
                "order.allow_add_wire=True 且已进入 L3，但 L3 精确分支定界暂不支持自动补线；"
                "为避免虚假 UNSAT 已显式降级为 NEEDS_CONFIRMATION（请人工确认补线方案）"
            )
            return _l3_downgrade_result("L3_ADD_WIRE_UNSUPPORTED", add_msg)

        if unknown_specs:
            return SolveResultV2(
                verdict="NEEDS_CONFIRMATION", snapshot_id=workspace.snapshot_id, order_id=order.order_id,
                solver_backend=self.name, solver_level=used_level, before_hazards=before_hazards,
                matrix=_build_order_matrix(workspace, order, primary_stock, None, None,
                                           fallback_verdict="NEEDS_CONFIRMATION", _pair_cache=pair_cache),
                issues=tuple(unknown_specs), reason="; ".join(i.detail for i in unknown_specs),
                optimality_proven=False,
            )

        # UNSAT: produce structured MUS / Hall witness / ranked MCS diagnostics.
        try:
            unsat_cert = diagnose_unsat(
                workspace,
                order,
                harnesses,
                required_targets,
                mechanical_findings=tuple(mechanical_failures),
                max_y_branch_combos=max_y_branch_combos,
            )
        except InconclusiveHallWitness as exc:
            return _l3_downgrade_result("INCONCLUSIVE_HALL_WITNESS", str(exc))
        except YBranchComboLimitExceeded as exc:
            return _l3_downgrade_result("Y_BRANCH_COMBO_LIMIT_EXCEEDED", str(exc))
        matrix = _build_order_matrix(workspace, order, primary_stock, None, None, _pair_cache=pair_cache)
        return SolveResultV2(
            verdict="UNSAT",
            snapshot_id=workspace.snapshot_id,
            order_id=order.order_id,
            solver_backend=self.name,
            solver_level=used_level,
            solutions=(),
            unsat_certificate=replace(unsat_cert, order_sha256=sha256_bytes(json_bytes(order.to_dict()))),
            before_hazards=before_hazards,
            after_hazards=(),
            matrix=matrix,
            reason=unsat_cert.reason,
            budget_exhausted=False,
            optimality_proven=not any_heuristic_path,
        )


register_backend(StdlibExactBackend())


def solve_v2(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    *,
    backend: str = "stdlib_exact",
    l3_node_budget: int | None = None,
    max_y_branch_combos: int | None = None,
) -> SolveResultV2:
    """Run the deterministic V2 solver on a verified workspace and work order."""
    solver = get_backend(backend)
    kwargs: dict[str, Any] = {}
    if l3_node_budget is not None:
        kwargs["l3_node_budget"] = l3_node_budget
    if max_y_branch_combos is not None:
        kwargs["max_y_branch_combos"] = max_y_branch_combos
    return solver.solve(workspace, order, **kwargs)


__all__ = [
    "SolverBackend",
    "StdlibExactBackend",
    "build_moves_and_cycles",
    "get_backend",
    "move_cost_for_conductor",
    "register_backend",
    "solve_v2",
]
