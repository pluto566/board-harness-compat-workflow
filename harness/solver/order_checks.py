"""Order-level feasibility guards that must fail closed before tiered solving."""

from __future__ import annotations

from ..contracts import HarnessTopologyV2, WorkOrderV2


def fixed_end_empty_lock_conflicts(order: WorkOrderV2, harness: HarnessTopologyV2) -> tuple[str, ...]:
    """Return `cid@end:cavity` for unparked terminals trapped in an empty lock on a non-movable end."""
    conflicts: list[str] = []
    for cond in harness.conductors:
        for term in cond.terminals:
            if term.parked or term.end_id in order.movable_ends:
                continue
            if term.cavity_id in order.empty_locks_for_end(term.end_id):
                conflicts.append(f"{cond.conductor_id}@{term.end_id}:{term.cavity_id}")
    return tuple(conflicts)
