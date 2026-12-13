"""Bind signal locks to the original wiring before evaluating proposed moves."""

from __future__ import annotations

from .order import LockConstraint, WorkOrderV2
from .topology import HarnessTopologyV2
from .workspace import WorkspaceEvidenceV2


def signal_lock_hits(
    workspace: WorkspaceEvidenceV2,
    order: WorkOrderV2,
    stock: HarnessTopologyV2,
    lock: LockConstraint,
) -> dict[str, tuple[str, ...]]:
    """Map each locked wire to the end(s) on which its signal or net was found."""
    if lock.kind != "signal":
        return {}
    slots = {(order.host_end_id, order.host_board_id, order.host_connector_ref)}
    for target in order.targets:
        if target.requirement == "required":
            slots.add((target.end_id, target.board_id, target.connector_ref))
            slots.add((order.host_end_id, target.host_board_id or order.host_board_id,
                       target.host_connector_ref or order.host_connector_ref))
    names = {name.upper() for name in lock.signals}
    matches: set[tuple[str, str]] = set()
    for end, board, ref in slots:
        if (lock.end_id and lock.end_id != end) or (lock.connector_ref and lock.connector_ref != ref):
            continue
        connector = workspace.get_board(board).connector_map().get(ref)
        if connector is None:
            continue
        for pin in connector.pins:
            spec = pin.electrical
            aliases = (spec.signal_name, spec.protocol, spec.bus_group)
            if pin.net_name in lock.nets or any(name and name.upper() in names for name in aliases):
                matches.add((end, pin.cavity_id))
    hits = {}
    for wire in stock.conductors:
        ends = {t.end_id for t in wire.terminals if not t.parked and (t.end_id, t.cavity_id) in matches}
        if ends:
            hits[wire.conductor_id] = tuple(sorted(ends))
    return hits
