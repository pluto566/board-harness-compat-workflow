"""Order-level feasibility guards that must fail closed before tiered solving."""

from __future__ import annotations

from collections.abc import Sequence

from ..contracts import HarnessTopologyV2, TargetSpec, WorkOrderV2
from ..io_utils import IssueV2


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
    order: WorkOrderV2,
    harnesses: Sequence[HarnessTopologyV2],
    required_targets: Sequence[TargetSpec],
) -> tuple[list[HarnessTopologyV2], IssueV2 | None]:
    """Drop harnesses whose final topology can never satisfy an empty lock; fail closed when none remain."""
    remaining: list[HarnessTopologyV2] = []
    blocked: list[tuple[HarnessTopologyV2, list[str]]] = []
    for harness in harnesses:
        ends = frozenset({e.end_id for e in harness.ends} - order.movable_ends)
        if _is_y_harness(harness, required_targets):
            ends = ends | {order.host_end_id}
        conflicts = _empty_lock_conflicts(order, harness, ends)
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
        f"不可动端或 Y 分支 host 端存在被原端子占用的空锁孔，无法通过改针清空: {conflicts}",
    )
