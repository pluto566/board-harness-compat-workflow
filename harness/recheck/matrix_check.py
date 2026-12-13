"""Independent matrix-slot resolution and Y-branch Cartesian-product verification helpers."""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping, Sequence

from ..contracts import (
    CompatibilityFinding,
    HarnessTopologyV2,
    SolveResultV2,
    TargetSpec,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from .circuit import _rc_simulate_assembly
from .rules import RecheckErrorV2, _rc_hazard_class, _rc_max_sev

DEFAULT_MAX_Y_BRANCH_COMBOS = 256


def _expected_matrix_slots(workspace: WorkspaceEvidenceV2, order: WorkOrderV2, stock: HarnessTopologyV2):
    """Derive every unique explicit slot and implicit sibling from the inputs."""
    slots: dict[tuple[str, str, str, str, str], bool] = {}
    for t in order.targets:
        if t.end_id not in stock.end_map() and t.requirement != "required":
            continue
        slot = (t.host_board_id or order.host_board_id, t.host_connector_ref or order.host_connector_ref,
                t.board_id, t.connector_ref, t.end_id)
        slots[slot] = slots.get(slot, False) or t.requirement == "required"
    explicit = {order.host_board_id, *(t.board_id for t in order.targets)}
    first = order.targets[0]
    if first.end_id in stock.end_map():
        for board in workspace.boards:
            if board.board_id not in explicit and first.connector_ref in board.connector_map():
                slots[order.host_board_id, order.host_connector_ref, board.board_id, first.connector_ref, first.end_id] = False
    return slots


def _check_hazard(hazard, board, ref, stock, state, findings):
    if hazard is None:
        raise RecheckErrorV2(f"矩阵复核失败: {board}.{ref} 缺少 {state} 风险记录")
    severity = _rc_max_sev(findings)
    if (hazard.board_id != board or hazard.connector_ref != ref or hazard.harness_id != stock.harness_id
            or hazard.state != state or hazard.compatible != (not findings)
            or hazard.max_severity != severity or hazard.hazard_class != _rc_hazard_class(severity)
            or _rc_max_sev(hazard.findings) != severity):
        raise RecheckErrorV2(f"矩阵复核失败: {board}.{ref} {state} 风险摘要不一致")


def _rc_verify_matrix(
    workspace: WorkspaceEvidenceV2, order: WorkOrderV2, stock: HarnessTopologyV2, result: SolveResultV2,
) -> None:
    remaining = _expected_matrix_slots(workspace, order, stock)
    sol = result.primary_solution
    for raw in result.matrix:
        cell = raw.with_hazard_pair(result.before_hazards, result.after_hazards)
        slot = (cell.host_board_id, cell.host_connector_ref, cell.target_board_id, cell.target_connector_ref, cell.target_end_id)
        hb, hc, board, ref, end = slot
        prefix = f"矩阵复核失败: {board}.{ref}"
        if slot not in remaining or cell.harness_id != stock.harness_id or cell.required != remaining.pop(slot):
            raise RecheckErrorV2(f"{prefix} 目标槽位、必选标志或线束身份不一致")
        if (cell.verdict != result.verdict or cell.moved_terminals != (sol.moved_terminals if sol else None)
                or cell.total_cost != (sol.total_cost if sol else None)):
            raise RecheckErrorV2(f"{prefix} 判定或代价不一致")
        tc = workspace.get_board(board).get_connector(ref)
        _, before = _rc_simulate_assembly(workspace, hb, hc, order.host_end_id, {end: tc}, stock, report_board_id=board)
        _check_hazard(cell.before_hazard, board, ref, stock, "before", before)
        if cell.before_compatible != (not before):
            raise RecheckErrorV2(f"{prefix} 改前兼容性不一致")
        if sol is None:
            if cell.after_compatible is not None or cell.after_hazard is not None or cell.regression_risk:
                raise RecheckErrorV2(f"{prefix} 无解时不应有改后状态")
            continue
        _, after = _rc_simulate_assembly(workspace, hb, hc, order.host_end_id, {end: tc},
                                         sol.candidate.topology, report_board_id=board)
        _check_hazard(cell.after_hazard, board, ref, stock, "after", after)
        if cell.after_compatible != (not after) or (cell.required and after):
            raise RecheckErrorV2(f"{prefix} 改后兼容性不一致或必选目标不兼容")
        if cell.regression_risk != bool(not before and after and not cell.required):
            raise RecheckErrorV2(f"{prefix} 误插风险不一致")
    if remaining:
        raise RecheckErrorV2(f"矩阵复核失败: 缺少槽位 {sorted(remaining)}")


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
