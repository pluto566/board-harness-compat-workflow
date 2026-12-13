"""Bench power-off continuity receipt template builder (`continuity-receipt/1`)."""

from __future__ import annotations

from typing import Any

from ..contracts import SolveResultV2, WorkOrderV2, WorkspaceEvidenceV2
from ..evidence.continuity import receipt_identity
from .sop_planner import _select_topologies


def build_continuity_receipt_template(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    solve_result: SolveResultV2,
) -> dict[str, Any]:
    """Build re-importable bench power-off continuity receipt template JSON (`continuity-receipt/1`)."""
    harness_id, before_topo, after_topo = _select_topologies(workspace, order, solve_result)
    target_topo = after_topo or before_topo
    pairs: list[dict[str, Any]] = []
    expected_checks: list[dict[str, Any]] = []

    if target_topo is not None:
        for cond in sorted(target_topo.conductors, key=lambda c: c.conductor_id):
            terms = [t for t in cond.terminals if not t.parked]
            if len(terms) < 2:
                continue
            for i in range(len(terms)):
                for j in range(i + 1, len(terms)):
                    ta, tb = terms[i], terms[j]
                    pairs.append(
                        {
                            "end_a": ta.end_id,
                            "cavity_a": ta.cavity_id,
                            "end_b": tb.end_id,
                            "cavity_b": tb.cavity_id,
                            "passed": False,
                            "resistance_mohm": None,
                            "conductor_id": cond.conductor_id,
                            "wire_color": cond.wire_color or "",
                            "signal_hint": cond.signal_hint or "",
                        }
                    )
            anchor = terms[0]
            for peer in terms[1:]:
                expected_checks.append(
                    {
                        "conductor_id": cond.conductor_id,
                        "wire_color": cond.wire_color or "",
                        "awg": cond.awg,
                        "signal_hint": cond.signal_hint or "",
                        "is_branch_splice": cond.is_branch,
                        "end_a": anchor.end_id,
                        "cavity_a": anchor.cavity_id,
                        "end_b": peer.end_id,
                        "cavity_b": peer.cavity_id,
                        "max_resistance_mohm": 500,
                        "measured_resistance_mohm": None,
                        "pass": None,
                    }
                )

    return {
        "schema": "continuity-receipt/1",
        "measurement_id": f"meas-{order.order_id}-{harness_id}-PENDING",
        "harness_id": harness_id,
        "snapshot_id": workspace.snapshot_id,
        "order_id": order.order_id,
        "verdict": solve_result.verdict,
        "measured_at": "YYYY-MM-DDTHH:MM:SSZ",
        "operator": "",
        "instrument": "",
        "max_resistance_mohm": 500,
        **(receipt_identity(workspace, target_topo, order.order_id) if target_topo else {}),
        "open_faults": [],
        "short_faults": [],
        "source": "bench_continuity_receipt_template",
        "pairs": pairs,
        "expected_checks": expected_checks,
        "instructions": "断电脱板状态下，使用万用表蜂鸣/低阻档逐项测量 pairs 导通阻值（整数 mΩ）并将 passed 置为 true，同时核验 PWR-GND 及相邻孔位绝缘阻值 > 1 MΩ；填写 operator、instrument、measured_at 后直接回导入工作区。",
    }
