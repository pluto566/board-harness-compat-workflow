"""Workspace evidence and continuity measurement contracts."""

from __future__ import annotations

from dataclasses import dataclass

from .base import (
    SCHEMA_WORKSPACE_V2,
    _ContractBase,
    _check_non_empty_str,
    _check_opt_int,
)
from .board import BoardArtifactV2
from .connector import ConnectorSpec, ViewTransform
from .order import LockConstraint, WorkOrderV2
from .topology import HarnessTopologyV2


@dataclass(frozen=True)
class ContinuityMeasurement(_ContractBase):
    """Physical bench multimeter / test-jig continuity verification receipt."""

    measurement_id: str
    harness_id: str
    measured_at: str
    operator: str
    instrument: str
    pairs: tuple[tuple[str, str, str, str, int | None], ...]
    all_passed: bool
    open_faults: tuple[str, ...] = ()
    short_faults: tuple[str, ...] = ()
    source: str = ""
    snapshot_id: str = ""
    order_id: str = ""
    topology_sha256: str = ""
    max_resistance_mohm: int | None = None
    verified_pairs: int = 0
    expected_pairs: int = 0
    raw_receipt: str = ""

    def __post_init__(self) -> None:
        _check_non_empty_str("measurement_id", self.measurement_id)
        _check_non_empty_str("harness_id", self.harness_id)
        _check_non_empty_str("measured_at", self.measured_at)
        for idx, pair in enumerate(self.pairs):
            if len(pair) != 5:
                raise ValueError(f"pairs[{idx}] 需为 5 元组 (end_a, cav_a, end_b, cav_b, mohm)")
            _check_opt_int(f"pairs[{idx}].resistance_mohm", pair[4], min_value=0)


@dataclass(frozen=True)
class WorkspaceEvidenceV2(_ContractBase):
    """Verified multi-board, multi-connector, multi-harness evidence workspace."""

    __slots__ = ("_board_index", "_catalog_index", "_inv_index")

    snapshot_id: str
    source: str
    boards: tuple[BoardArtifactV2, ...]
    connectors: tuple[ConnectorSpec, ...]
    inventory: tuple[HarnessTopologyV2, ...]
    protected_signals: frozenset[str]
    scope: str = "design_connectivity"
    continuity_measurements: tuple[ContinuityMeasurement, ...] = ()
    evidence_tier: str = "eda_verified"
    trust_verified: bool = True
    schema: str = SCHEMA_WORKSPACE_V2

    def __post_init__(self) -> None:
        _check_non_empty_str("snapshot_id", self.snapshot_id)
        _check_non_empty_str("source", self.source)
        board_index = {b.board_id: b for b in self.boards}
        if len(board_index) != len(self.boards):
            raise ValueError("WorkspaceEvidenceV2 存在重复 board_id")
        catalog_index = {c.part_number: c for c in self.connectors}
        if len(catalog_index) != len(self.connectors):
            raise ValueError("WorkspaceEvidenceV2 存在重复 ConnectorSpec.part_number")
        inv_index = {h.harness_id: h for h in self.inventory}
        if len(inv_index) != len(self.inventory):
            raise ValueError("WorkspaceEvidenceV2 存在重复 harness_id")
        object.__setattr__(self, "_board_index", board_index)
        object.__setattr__(self, "_catalog_index", catalog_index)
        object.__setattr__(self, "_inv_index", inv_index)

    def board_map(self) -> dict[str, BoardArtifactV2]:
        return dict(self._board_index)  # type: ignore[attr-defined]

    def get_board(self, board_id: str) -> BoardArtifactV2:
        board = self._board_index.get(board_id)  # type: ignore[attr-defined]
        if board is not None:
            return board
        raise KeyError(f"工作区不存在板卡 {board_id!r}")

    def connector_catalog_map(self) -> dict[str, ConnectorSpec]:
        return dict(self._catalog_index)  # type: ignore[attr-defined]

    def inventory_map(self) -> dict[str, HarnessTopologyV2]:
        return dict(self._inv_index)  # type: ignore[attr-defined]

    def get_harness(self, harness_id: str) -> HarnessTopologyV2:
        harness = self._inv_index.get(harness_id)  # type: ignore[attr-defined]
        if harness is not None:
            return harness
        raise KeyError(f"工作区不存在库存线束 {harness_id!r}")

    def find_view(
        self,
        part_number: str,
        face: str,
        key_orientation: str,
        reference_edge: str = "left",
    ) -> ViewTransform | None:
        spec = self._catalog_index.get(part_number)  # type: ignore[attr-defined]
        if spec is None:
            return None
        return spec.find_view(face, key_orientation, reference_edge=reference_edge)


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
