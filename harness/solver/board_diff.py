"""Board revision pinout diff, cross-revision hazard evaluation, and repin review helpers."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ..contracts import (
    BoardConnectorV2,
    BoardPinV2,
    HarnessTopologyV2,
    RecheckProofV2,
    SolveResultV2,
    TargetSpec,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from .electrical import evaluate_board_pair_hazard

_EL_FIELDS: tuple[str, ...] = (
    "bus_group", "protocol", "role", "signal_name", "direction",
    "voltage_nom_mv", "voltage_min_mv", "voltage_max_mv", "max_tolerant_mv",
    "current_ma", "isolation_domain", "diff_pair_id", "active_low", "pull_type", "pinmux_group",
)
_PIN_COMPARE_FIELDS: tuple[str, ...] = (
    "net_name", "pad_id", *_EL_FIELDS, "device_pins", "pin_names", "series_components",
)


def _cavity_sort_key(cavity_id: str) -> tuple[int, int, str]:
    return (0, int(cavity_id), "") if cavity_id.isdigit() else (1, 0, cavity_id)


def _pin_snapshot(pin: BoardPinV2 | None) -> dict[str, Any] | None:
    if pin is None:
        return None
    return {
        "cavity_id": pin.cavity_id,
        "pad_id": pin.pad_id,
        "net_name": pin.net_name,
        **{f: getattr(pin.electrical, f) for f in _EL_FIELDS},
        "device_pins": list(pin.device_pins),
        "pin_names": list(pin.pin_names),
        "series_components": list(pin.series_components),
    }


def _pair_hazard(
    ws: WorkspaceEvidenceV2, host_id: str, target_id: str, topo: HarnessTopologyV2,
    h_conn: str, t_conn: str, h_end: str, t_end: str, state: str,
) -> dict[str, Any]:
    return evaluate_board_pair_hazard(
        ws, host_id, target_id, topo,
        host_connector_ref=h_conn, target_connector_ref=t_conn,
        host_end_id=h_end, target_end_id=t_end, state=state,
    ).to_dict()


def _infer_diff_context(
    ws: WorkspaceEvidenceV2, host_id: str, old_id: str, new_id: str, harness_id: str | None,
    h_conn_arg: str | None, t_conn_arg: str | None, h_end_arg: str | None, t_end_arg: str | None,
) -> tuple[str, str, str, str, BoardConnectorV2, BoardConnectorV2, HarnessTopologyV2 | None]:
    host_b, old_b, new_b = ws.get_board(host_id), ws.get_board(old_id), ws.get_board(new_id)
    if h_conn_arg is None:
        if not host_b.connectors:
            raise ValueError(f"主板 {host_id!r} 未包含任何连接器")
        h_conn = host_b.connectors[0].connector_ref
    else:
        host_b.get_connector(h_conn_arg)
        h_conn = h_conn_arg

    if t_conn_arg is None:
        old_refs = [c.connector_ref for c in old_b.connectors]
        new_refs = [c.connector_ref for c in new_b.connectors]
        common = [r for r in new_refs if r in set(old_refs)]
        t_conn = h_conn if h_conn in common else (common[0] if common else (new_refs[0] if new_refs else (old_refs[0] if old_refs else "")))
        if not t_conn:
            raise ValueError(f"目标板 {old_id!r}/{new_id!r} 未包含连接器")
    else:
        t_conn = t_conn_arg

    old_conn, new_conn = old_b.get_connector(t_conn), new_b.get_connector(t_conn)
    eval_h = ws.get_harness(harness_id) if harness_id else (ws.inventory[0] if ws.inventory else None)
    if h_end_arg is None:
        slot_match = [e.end_id for e in eval_h.ends if e.board_slot in (host_id, "host")] if eval_h else []
        h_end = slot_match[0] if slot_match else (eval_h.ends[0].end_id if eval_h and eval_h.ends else "A")
    else:
        h_end = h_end_arg
    if t_end_arg is None:
        other = [e.end_id for e in eval_h.ends if e.end_id != h_end] if eval_h else []
        t_end = other[0] if other else "B"
    else:
        t_end = t_end_arg
    return h_conn, t_conn, h_end, t_end, old_conn, new_conn, eval_h


def diff_board_revisions(
    workspace: WorkspaceEvidenceV2,
    host_board_id: str,
    old_target_id: str,
    new_target_id: str,
    *,
    harness_id: str | None = None,
    host_connector_ref: str | None = None,
    target_connector_ref: str | None = None,
    host_end_id: str | None = None,
    target_end_id: str | None = None,
    movable_ends: Sequence[str] | frozenset[str] | None = None,
    order_id: str | None = None,
) -> tuple[dict[str, Any], WorkOrderV2]:
    """Compare pinouts between two target board revisions and build a WorkOrderV2 for the new revision."""
    h_conn, t_conn, h_end, t_end, old_conn, new_conn, eval_h = _infer_diff_context(
        workspace, host_board_id, old_target_id, new_target_id,
        harness_id, host_connector_ref, target_connector_ref, host_end_id, target_end_id,
    )
    old_pins, new_pins = old_conn.pin_map(), new_conn.pin_map()
    pin_diffs: list[dict[str, Any]] = []
    counts = {"unchanged": 0, "modified": 0, "added": 0, "removed": 0}
    for cav in sorted(set(old_pins) | set(new_pins), key=_cavity_sort_key):
        old_s, new_s = _pin_snapshot(old_pins.get(cav)), _pin_snapshot(new_pins.get(cav))
        if old_s is None:
            status, changed = "added", []
        elif new_s is None:
            status, changed = "removed", []
        else:
            changed = [f for f in _PIN_COMPARE_FIELDS if old_s[f] != new_s[f]]
            status = "modified" if changed else "unchanged"
        counts[status] += 1
        pin_diffs.append({"cavity_id": cav, "status": status, "changed_fields": changed, "old": old_s, "new": new_s})

    diff_summary = {
        "total_cavities": len(pin_diffs),
        **counts,
        "changed_cavities": [d["cavity_id"] for d in pin_diffs if d["status"] != "unchanged"],
        "old_part_number": old_conn.part_number,
        "new_part_number": new_conn.part_number,
        "part_number_changed": old_conn.part_number != new_conn.part_number,
    }
    before_old = _pair_hazard(workspace, host_board_id, old_target_id, eval_h, h_conn, t_conn, h_end, t_end, "before") if eval_h else None
    before_new = _pair_hazard(workspace, host_board_id, new_target_id, eval_h, h_conn, t_conn, h_end, t_end, "before") if eval_h else None

    targets_list: list[TargetSpec] = [
        TargetSpec(
            board_id=new_target_id, connector_ref=t_conn, end_id=t_end,
            requirement="required", host_board_id=host_board_id, host_connector_ref=h_conn,
        )
    ]
    for b in workspace.boards:
        if b.board_id not in (host_board_id, new_target_id) and t_conn in b.connector_map():
            targets_list.append(
                TargetSpec(
                    board_id=b.board_id, connector_ref=t_conn, end_id=t_end,
                    requirement="optional", host_board_id=host_board_id, host_connector_ref=h_conn,
                )
            )

    order = WorkOrderV2(
        order_id=order_id or f"diff:{host_board_id}:{old_target_id}->{new_target_id}",
        host_board_id=host_board_id,
        host_connector_ref=h_conn,
        host_end_id=h_end,
        targets=tuple(targets_list),
        inventory_mode="specific" if harness_id else "auto_select",
        candidate_harnesses=(harness_id,) if harness_id else (),
        movable_ends=frozenset(movable_ends) if movable_ends is not None else frozenset({t_end}),
        protected_signals=workspace.protected_signals,
        title=f"板卡改版兼容与改针差异审查: {host_board_id} + {old_target_id} -> {new_target_id}",
        source="harness.solver.board_diff",
    )
    diff_base: dict[str, Any] = {
        "host_board_id": host_board_id,
        "old_target_id": old_target_id,
        "new_target_id": new_target_id,
        "host_connector_ref": h_conn,
        "target_connector_ref": t_conn,
        "host_end_id": h_end,
        "target_end_id": t_end,
        "harness_id": harness_id,
        "evaluated_harness_id": eval_h.harness_id if eval_h is not None else None,
        "pin_diffs": pin_diffs,
        "diff_summary": diff_summary,
        "before_on_old_target": before_old,
        "before_on_new_target": before_new,
    }
    return diff_base, order


def _render_diff_markdown(
    diff_base: dict[str, Any],
    solve_result: SolveResultV2,
    recheck_proof: RecheckProofV2,
    after_old_hazard: dict[str, Any] | None,
) -> str:
    ds = diff_base["diff_summary"]
    lines = [
        f"# 板卡改版差异与兼容审查报告 — {diff_base['host_board_id']}: {diff_base['old_target_id']} -> {diff_base['new_target_id']}",
        "",
        f"- **最终判定**: `{solve_result.verdict}` | **独立复核**: `{'PASSED' if recheck_proof.passed else 'FAILED'}`",
        f"- **连接器**: 主板 `{diff_base['host_connector_ref']}` (端 `{diff_base['host_end_id']}`) -> "
        f"目标 `{diff_base['target_connector_ref']}` (端 `{diff_base['target_end_id']}`)",
        f"- **针脚变更统计**: 总孔位 `{ds['total_cavities']}` | 未变 `{ds['unchanged']}` | "
        f"修改 `{ds['modified']}` | 新增 `{ds['added']}` | 移除 `{ds['removed']}`",
    ]
    changed = [d for d in diff_base["pin_diffs"] if d["status"] != "unchanged"]
    if changed:
        lines.extend(["", "## 针脚定义变更明细", "| 孔位 | 状态 | 旧版网络/信号 | 新版网络/信号 | 变更字段 |", "| --- | --- | --- | --- | --- |"])
        for d in changed:
            old_lbl = f"{d['old']['net_name']} ({d['old']['protocol']}/{d['old']['role']})" if d["old"] else "-"
            new_lbl = f"{d['new']['net_name']} ({d['new']['protocol']}/{d['new']['role']})" if d["new"] else "-"
            lines.append(f"| `{d['cavity_id']}` | `{d['status']}` | {old_lbl} | {new_lbl} | `{', '.join(d['changed_fields']) or '-'}` |")

    sol = solve_result.primary_solution
    if sol is not None:
        lines.extend(["", "## 新版改针与选型方案", f"- **推荐线束**: `{sol.harness_id}` | **动针数**: `{sol.moved_terminals}` | **总代价**: `{sol.total_cost}`"])
        for mv in sol.moves:
            lines.append(f"  - 导线 `{mv.conductor_id}` ({mv.end_id}端): `{mv.from_cavity}` -> `{mv.to_cavity}` (代价 {mv.cost})")

    if after_old_hazard is not None:
        sev, compat = after_old_hazard["max_severity"], after_old_hazard["compatible"]
        lines.extend([
            "",
            "## 改后线束反插旧版板卡风险评估",
            f"- **反插 `{diff_base['old_target_id']}` 兼容**: `{compat}` | **最高危害等级**: `{sev}` (`{after_old_hazard['hazard_class']}`)",
        ])
        if sev in ("S0", "S1"):
            lines.append(f"- **[安全警示 {sev}]** 改后线束若误插回旧版 `{diff_base['old_target_id']}` 将触发 {sev} 级烧板/器件损坏风险！")
    return "\n".join(lines)


def finalize_board_diff_report(
    workspace: WorkspaceEvidenceV2,
    diff_base: dict[str, Any],
    order: WorkOrderV2,
    solve_result: SolveResultV2,
    recheck_proof: RecheckProofV2,
) -> dict[str, Any]:
    """Assemble final board revision diff report including cross-plugging hazard after repinning."""
    sol = solve_result.primary_solution
    after_old_hazard = (
        _pair_hazard(
            workspace, diff_base["host_board_id"], diff_base["old_target_id"], sol.candidate.topology,
            diff_base["host_connector_ref"], diff_base["target_connector_ref"],
            diff_base["host_end_id"], diff_base["target_end_id"], "after",
        )
        if sol is not None
        else None
    )
    return {
        "snapshot_id": workspace.snapshot_id, "evidence_tier": workspace.evidence_tier,
        "host_board_id": diff_base["host_board_id"], "old_target_id": diff_base["old_target_id"],
        "new_target_id": diff_base["new_target_id"], "host_connector_ref": diff_base["host_connector_ref"],
        "target_connector_ref": diff_base["target_connector_ref"], "host_end_id": diff_base["host_end_id"],
        "target_end_id": diff_base["target_end_id"], "pin_diffs": diff_base["pin_diffs"],
        "diff_summary": diff_base["diff_summary"],
        "before_hazards": {
            "before_on_old_target": diff_base.get("before_on_old_target"),
            "before_on_new_target": diff_base.get("before_on_new_target"),
        },
        "verdict": solve_result.verdict, "order": order.to_dict(),
        "solve_result": solve_result.to_dict(), "recheck_proof": recheck_proof.to_dict(),
        "after_on_old_target_hazard": after_old_hazard,
        "summary_markdown": _render_diff_markdown(diff_base, solve_result, recheck_proof, after_old_hazard),
    }


__all__ = ["diff_board_revisions", "finalize_board_diff_report"]
