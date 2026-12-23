"""Order-level feasibility guards that must fail closed before tiered solving."""

from __future__ import annotations

from collections.abc import Sequence

from ..contracts import BoardConnectorV2, ConductorV2, HarnessTopologyV2, TargetSpec, WorkOrderV2, WorkspaceEvidenceV2
from ..contracts.signal_locks import signal_lock_hits
from ..io_utils import IssueV2
from .common import _compute_end_locks
from .net_eval import evaluate_net_compatibility
from .protocols import _is_driver, _norm_protocol, _norm_role


def _possible_rail_end(wire: ConductorV2, end: str, connector: BoardConnectorV2, order: WorkOrderV2) -> bool:
    for term in wire.terminals_on_end(end):
        if not term.parked:
            pin = connector.pin_by_cavity(term.cavity_id)
            return end in order.movable_ends or (pin is not None and _norm_protocol(pin) in ("PWR", "GND"))
    return False


def _unverified_electrical_inputs(
    workspace: WorkspaceEvidenceV2, order: WorkOrderV2, stock: HarnessTopologyV2,
    targets: Sequence[TargetSpec],
) -> list[IssueV2]:
    """Check plausible remappings too. The original wiring may cross two transmitters."""
    issues = []
    for target in targets:
        host = workspace.get_board(target.host_board_id or order.host_board_id).get_connector(
            target.host_connector_ref or order.host_connector_ref)
        other = workspace.get_board(target.board_id).get_connector(target.connector_ref)
        source = f"{stock.harness_id}#{target.board_id}.{target.connector_ref}"
        pins = (*host.pins, *other.pins)
        if any(_norm_protocol(p) == "PWR" and _norm_role(p) == "sink" and p.electrical.current_ma for p in pins):
            for wire in stock.conductors:
                if (wire.rated_current_ma is None
                        and _possible_rail_end(wire, order.host_end_id, host, order)
                        and _possible_rail_end(wire, target.end_id, other, order)):
                    issues.append(IssueV2("WIRE_RATING_UNKNOWN", source,
                                          f"请在库存中核实导线 {wire.conductor_id} 的额定电流 rated_current_ma"))
            if order.allow_add_wire and not stock.conductors:
                issues.append(IssueV2("WIRE_RATING_UNKNOWN", source, "请先提供拟增加导线的额定电流 rated_current_ma"))
        if not any(p.electrical.max_tolerant_mv is None and p.electrical.voltage_nom_mv is not None
                   and not _is_driver(p) and _norm_protocol(p) not in ("PWR", "GND", "NC", "SHIELD") for p in pins):
            continue
        for hp in host.pins:
            for tp in other.pins:
                if _norm_protocol(hp) != _norm_protocol(tp):
                    continue
                problems = evaluate_net_compatibility((hp, tp))
                if problems and all(f.code == "LOGIC_TOLERANCE_UNKNOWN" for f in problems):
                    issues.append(IssueV2("LOGIC_TOLERANCE_UNKNOWN", source, problems[0].message))
    return issues


def _empty_lock_conflicts(
    order: WorkOrderV2, harness: HarnessTopologyV2, ends: frozenset[str],
) -> list[str]:
    return [
        f"{cond.conductor_id}@{term.end_id}:{term.cavity_id}"
        for cond in harness.conductors
        for term in cond.terminals
        if not term.parked and term.end_id in ends and term.cavity_id in order.empty_locks_for_end(term.end_id)
    ]


def _is_y_harness(harness: HarnessTopologyV2, required_targets: Sequence[TargetSpec]) -> bool:
    target_ends = {t.end_id for t in required_targets}
    return len(target_ends) > 1 or len(harness.ends) > 2 or any(c.is_branch for c in harness.conductors)


def screen_empty_lock_harnesses(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    harnesses: Sequence[HarnessTopologyV2],
    required_targets: Sequence[TargetSpec],
) -> tuple[list[HarnessTopologyV2], IssueV2 | None]:
    """Drop harnesses whose final topology can never satisfy an empty lock; fail closed when none remain."""
    remaining: list[HarnessTopologyV2] = []
    blocked: list[tuple[HarnessTopologyV2, list[str]]] = []
    for harness in harnesses:
        ends = frozenset({e.end_id for e in harness.ends} - order.movable_ends)
        conflicts = _empty_lock_conflicts(order, harness, ends)
        host_end = order.host_end_id
        empty = order.empty_locks_for_end(host_end)
        if empty and host_end not in ends and _is_y_harness(harness, required_targets):
            host = workspace.get_board(order.host_board_id).get_connector(order.host_connector_ref)
            targets = [workspace.get_board(t.board_id).get_connector(t.connector_ref) for t in required_targets]
            locked, _ = _compute_end_locks(
                workspace, order, harness, host, targets, host_end, is_host_end=True,
                catalog=workspace.connector_catalog_map(),
            )
            conflicts.extend(
                f"{c.conductor_id}@{host_end}:{t.cavity_id}" for c in harness.conductors
                if c.conductor_id in locked for t in c.terminals_on_end(host_end)
                if not t.parked and t.cavity_id in empty
            )
        if conflicts:
            blocked.append((harness, conflicts))
        else:
            remaining.append(harness)
    if not blocked:
        return list(harnesses), None
    if remaining:
        return remaining, None
    _, conflicts = blocked[0]
    return [], IssueV2(
        "EMPTY_LOCK_FIXED_END_CONFLICT",
        f"{order.source}#locks",
        f"不可动端或已锁定的 Y 分支主机端存在被原端子占用的空锁孔，无法通过改针清空: {conflicts}",
    )


def _validate_order_inputs(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
) -> tuple[list[IssueV2], list[HarnessTopologyV2], list[TargetSpec]]:
    issues: list[IssueV2] = []
    board_map = workspace.board_map()
    inv_map = workspace.inventory_map()

    if order.host_board_id not in board_map:
        issues.append(IssueV2("UNKNOWN_BOARD", f"{order.source}#host_board_id", f"工作区不存在主板 {order.host_board_id!r}"))
    else:
        host_b = board_map[order.host_board_id]
        if order.host_connector_ref not in host_b.connector_map():
            issues.append(
                IssueV2(
                    "UNKNOWN_CONNECTOR",
                    f"{order.source}#host_connector_ref",
                    f"主板 {order.host_board_id} 不存在连接器 {order.host_connector_ref!r}",
                )
            )

    required_targets = [t for t in order.targets if t.requirement == "required"]
    if not required_targets:
        issues.append(IssueV2("TARGET_BOARDS", f"{order.source}#targets", "需要至少一个 required 目标板卡"))
    for idx, t in enumerate(order.targets):
        if t.board_id not in board_map:
            issues.append(IssueV2("TARGET_BOARDS", f"{order.source}#targets[{idx}]", f"未知目标板卡 {t.board_id!r}"))
        elif t.connector_ref not in board_map[t.board_id].connector_map():
            issues.append(
                IssueV2(
                    "UNKNOWN_CONNECTOR",
                    f"{order.source}#targets[{idx}].connector_ref",
                    f"板卡 {t.board_id} 不存在连接器 {t.connector_ref!r}",
                )
            )

    for idx, lk in enumerate(order.locks):
        if lk.kind == "visual" and not lk.resolved_cavity:
            issues.append(
                IssueV2(
                    "VIEW_UNRESOLVED",
                    f"{order.source}#locks[{idx}]",
                    "视觉锁孔尚未解析为确定物理孔号，请先完成视角/方向确认",
                )
            )

    harnesses: list[HarnessTopologyV2] = []
    if order.candidate_harnesses:
        for hid in order.candidate_harnesses:
            if hid not in inv_map:
                issues.append(IssueV2("UNKNOWN_INVENTORY", f"{order.source}#candidate_harnesses", f"未知库存线束 {hid!r}"))
            else:
                harnesses.append(inv_map[hid])
    else:
        if order.inventory_mode == "specific":
            issues.append(IssueV2("UNKNOWN_INVENTORY", f"{order.source}#candidate_harnesses", "specific 模式需指定库存线束编号"))
        else:
            harnesses = sorted(workspace.inventory, key=lambda h: h.harness_id)
            if not harnesses:
                issues.append(IssueV2("UNKNOWN_INVENTORY", f"{order.source}#inventory", "工作区没有可用库存线束"))

    if issues:
        return issues, harnesses, required_targets
    harnesses, lock_issue = screen_empty_lock_harnesses(workspace, order, harnesses, required_targets)
    if lock_issue is not None:
        issues.append(lock_issue)
    if issues:
        return issues, harnesses, required_targets
    for stock in harnesses:
        for wire in stock.conductors:
            if len({t.end_id for t in wire.terminals}) != len(wire.terminals):
                issues.append(IssueV2(
                    "UNSUPPORTED_LOCAL_LINK", f"{stock.harness_id}#{wire.conductor_id}",
                    "同一导线在同一端有多个端头。当前改针操作无法唯一标识端头，请核对同端回路与短接风险",
                ))
        for lock in order.locks:
            if lock.kind == "signal" and not signal_lock_hits(workspace, order, stock, lock):
                issues.append(IssueV2(
                    "UNRESOLVED_SIGNAL_LOCK", f"{stock.harness_id}#locks",
                    f"信号锁未命中原线序中的有效端头 {lock.signals or lock.nets}",
                ))
    return issues, harnesses, required_targets
