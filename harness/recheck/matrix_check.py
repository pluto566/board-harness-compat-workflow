"""Independent matrix-slot resolution and Y-branch Cartesian-product verification helpers."""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping, Sequence

from ..contracts import (
    CompatibilityFinding,
    HarnessTopologyV2,
    MatrixCellV2,
    TargetSpec,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from .circuit import _rc_simulate_assembly
from .rules import RecheckErrorV2

DEFAULT_MAX_Y_BRANCH_COMBOS = 256


def _rc_resolve_matrix_slot(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    harness: HarnessTopologyV2,
    cell: MatrixCellV2,
    consumed_target_indices: set[int],
) -> tuple[str, str, str]:
    """Dynamically resolve (host_connector_ref, target_connector_ref, target_end_id) for a MatrixCellV2."""
    bh = cell.before_hazard
    ah = cell.after_hazard
    if bh is not None and ah is not None and bh.connector_ref != ah.connector_ref:
        raise RecheckErrorV2(
            f"矩阵复核失败: {cell.target_board_id} before/after 危害记录连接器位号不一致 "
            f"({bh.connector_ref!r} vs {ah.connector_ref!r})"
        )
    cell_conn_ref = (
        bh.connector_ref if bh is not None else (ah.connector_ref if ah is not None else None)
    )
    board = workspace.get_board(cell.target_board_id)
    board_conns = board.connector_map()
    harness_ends = harness.end_map()

    def _pick(candidates: list[tuple[int, TargetSpec]]) -> tuple[int, TargetSpec] | None:
        if not candidates:
            return None
        for idx, spec in candidates:
            if idx not in consumed_target_indices:
                consumed_target_indices.add(idx)
                return idx, spec
        return candidates[0]

    board_matches = [
        (idx, t)
        for idx, t in enumerate(order.targets)
        if t.board_id == cell.target_board_id
    ]
    matched: tuple[int, TargetSpec] | None = None
    if cell_conn_ref is not None:
        exact_host = [
            (idx, t)
            for idx, t in board_matches
            if t.connector_ref == cell_conn_ref
            and (t.host_board_id or order.host_board_id) == cell.host_board_id
        ]
        exact_conn = [(idx, t) for idx, t in board_matches if t.connector_ref == cell_conn_ref]
        matched = _pick(exact_host) or _pick(exact_conn)
    else:
        exact_host = [
            (idx, t)
            for idx, t in board_matches
            if (t.host_board_id or order.host_board_id) == cell.host_board_id
        ]
        matched = _pick(exact_host) or _pick(board_matches)

    if matched is not None:
        _, spec = matched
        return (spec.host_connector_ref or order.host_connector_ref), spec.connector_ref, spec.end_id

    if cell_conn_ref is not None:
        t_ref = cell_conn_ref
    elif order.targets and order.targets[0].connector_ref in board_conns:
        t_ref = order.targets[0].connector_ref
    elif order.host_connector_ref in board_conns:
        t_ref = order.host_connector_ref
    elif board.connectors:
        t_ref = board.connectors[0].connector_ref
    else:
        raise RecheckErrorV2(f"矩阵复核失败: 目标板 {cell.target_board_id} 无可用连接器位号")

    t_end: str | None = None
    for t in order.targets:
        if t.connector_ref == t_ref and t.end_id in harness_ends:
            t_end = t.end_id
            break
    if t_end is None and order.targets and order.targets[0].end_id in harness_ends:
        t_end = order.targets[0].end_id
    if t_end is None:
        non_host = [e for e in harness.ends if e.end_id != order.host_end_id]
        slot_end = next((e.end_id for e in non_host if e.board_slot == cell.target_board_id), None)
        ref_end = next((e.end_id for e in non_host if e.connector_ref == t_ref), None)
        t_end = slot_end or ref_end or (non_host[0].end_id if non_host else None)
    if t_end is None:
        raise RecheckErrorV2(
            f"矩阵复核失败: 无法为目标板 {cell.target_board_id}.{t_ref} 匹配线束 {harness.harness_id} 的目标端别"
        )
    return order.host_connector_ref, t_ref, t_end


def _rc_verify_y_branch_combos(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    by_end_req: Mapping[str, Sequence[TargetSpec]],
    topology: HarnessTopologyV2,
    *,
    max_combos: int = DEFAULT_MAX_Y_BRANCH_COMBOS,
) -> tuple[int, list[CompatibilityFinding], int | None]:
    """Simulate full Cartesian product of multi-end required targets with cap protection.

    Returns (total_merged, findings, overflow_combo_count_or_none).
    """
    if not isinstance(max_combos, int) or isinstance(max_combos, bool) or max_combos < 1:
        raise ValueError(f"max_y_branch_combos 必须为 >= 1 的整数，收到 {max_combos!r}")
    sorted_ends = sorted(by_end_req)
    end_lists = [by_end_req[eid] for eid in sorted_ends]
    combo_count = math.prod(len(tl) for tl in end_lists)
    if combo_count > max_combos:
        return 0, [], combo_count

    total_merged = 0
    findings: list[CompatibilityFinding] = []
    for combo_targets in itertools.product(*end_lists):
        combo_conns = {
            t.end_id: workspace.get_board(t.board_id).get_connector(t.connector_ref)
            for t in combo_targets
        }
        combo_label = "+".join(f"{t.end_id}:{t.board_id}.{t.connector_ref}" for t in combo_targets)
        mc, fds = _rc_simulate_assembly(
            workspace,
            order.host_board_id,
            order.host_connector_ref,
            order.host_end_id,
            combo_conns,
            topology,
            report_board_id=combo_label,
        )
        total_merged += mc
        findings.extend(fds)
    return total_merged, findings, None
