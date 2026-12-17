"""Order-level multi-board / multi-connector compatibility matrix builder."""

from __future__ import annotations

from collections import defaultdict

from ..contracts import (
    HarnessTopologyV2,
    HazardAssessment,
    MatrixCellV2,
    SolveSolutionV2,
    TargetSpec,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from .electrical import evaluate_board_pair_hazard


def _build_order_matrix(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    after_topo: HarnessTopologyV2 | None,
    primary_sol: SolveSolutionV2 | None,
    *,
    fallback_verdict: str = "UNSAT",
    _pair_cache: dict[tuple[int, str, str, str, str, str, str], HazardAssessment] | None = None,
) -> tuple[MatrixCellV2, ...]:
    """Build before/after compatibility matrix across all target connectors and sibling boards."""
    req_slots = {
        (t.host_board_id or order.host_board_id, t.host_connector_ref or order.host_connector_ref,
         t.board_id, t.connector_ref, t.end_id)
        for t in order.targets
        if t.requirement == "required"
    }
    targets_by_board: dict[str, list[TargetSpec]] = defaultdict(list)
    for t in order.targets:
        targets_by_board[t.board_id].append(t)

    stock_ends = stock.end_map()
    other_ends = [e.end_id for e in stock.ends if e.end_id != order.host_end_id]
    in_stock_targets = [t for t in order.targets if t.end_id in stock_ends]
    canon_pool = in_stock_targets or list(order.targets)
    if canon_pool:
        canon_target = min(canon_pool, key=lambda t: (t.end_id, t.connector_ref, t.board_id))
        default_end = canon_target.end_id
        default_conn = canon_target.connector_ref
    else:
        default_end = other_ends[0] if other_ends else ""
        default_conn = ""

    cells: list[MatrixCellV2] = []
    for board in workspace.boards:
        b_conns = board.connector_map()
        explicit_targets = targets_by_board.get(board.board_id)
        if explicit_targets:
            slots: list[tuple[str, str, str, str, bool]] = []
            seen_slots: set[tuple[str, str, str, str]] = set()
            for t in explicit_targets:
                host_b = t.host_board_id or order.host_board_id
                host_c = t.host_connector_ref or order.host_connector_ref
                key = (host_b, host_c, t.connector_ref, t.end_id)
                if key in seen_slots:
                    continue
                seen_slots.add(key)
                is_req = (host_b, host_c, board.board_id, t.connector_ref, t.end_id) in req_slots
                slots.append((host_b, host_c, t.connector_ref, t.end_id, is_req))
            slots.sort(key=lambda item: (not item[4], item[0], item[1], item[2], item[3]))
        else:
            if board.board_id == order.host_board_id:
                continue
            conn_ref = default_conn or (board.connectors[0].connector_ref if board.connectors else "")
            if not conn_ref or not default_end:
                continue
            slots = [(order.host_board_id, order.host_connector_ref, conn_ref, default_end, False)]

        stock_id = id(stock)
        after_id = id(after_topo) if after_topo is not None else 0
        for host_b, host_c, conn_ref, end_id, is_req in slots:
            if conn_ref not in b_conns or (end_id not in stock_ends and not is_req):
                continue
            b_key = (stock_id, host_b, host_c, board.board_id, conn_ref, end_id, "before")
            before_h = _pair_cache.get(b_key) if _pair_cache is not None else None
            if before_h is None:
                before_h = evaluate_board_pair_hazard(
                    workspace,
                    host_b,
                    board.board_id,
                    stock,
                    host_connector_ref=host_c,
                    target_connector_ref=conn_ref,
                    host_end_id=order.host_end_id,
                    target_end_id=end_id,
                    state="before",
                )
                if _pair_cache is not None:
                    _pair_cache[b_key] = before_h
            after_h: HazardAssessment | None = None
            after_compat: bool | None = None
            if after_topo is not None:
                a_key = (after_id, host_b, host_c, board.board_id, conn_ref, end_id, "after")
                after_h = _pair_cache.get(a_key) if _pair_cache is not None else None
                if after_h is None:
                    after_h = evaluate_board_pair_hazard(
                        workspace,
                        host_b,
                        board.board_id,
                        after_topo,
                        host_connector_ref=host_c,
                        target_connector_ref=conn_ref,
                        host_end_id=order.host_end_id,
                        target_end_id=end_id,
                        state="after",
                    )
                    if _pair_cache is not None:
                        _pair_cache[a_key] = after_h
                after_compat = after_h.compatible
            regression = bool(before_h.compatible and after_compat is False and not is_req)
            cells.append(
                MatrixCellV2(
                    host_board_id=host_b,
                    target_board_id=board.board_id,
                    harness_id=stock.harness_id,
                    required=is_req,
                    before_compatible=before_h.compatible,
                    after_compatible=after_compat,
                    verdict=primary_sol.verdict if primary_sol is not None else fallback_verdict,
                    moved_terminals=primary_sol.moved_terminals if primary_sol is not None else None,
                    total_cost=primary_sol.total_cost if primary_sol is not None else None,
                    before_hazard=before_h,
                    after_hazard=after_h,
                    regression_risk=regression,
                    host_connector_ref=host_c,
                    target_connector_ref=conn_ref,
                    target_end_id=end_id,
                )
            )
    return tuple(cells)
