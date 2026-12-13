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
        board_ids = [b.board_id for b in self.boards]
        if len(board_ids) != len(set(board_ids)):
            raise ValueError("WorkspaceEvidenceV2 存在重复 board_id")
        conn_parts = [c.part_number for c in self.connectors]
        if len(conn_parts) != len(set(conn_parts)):
            raise ValueError("WorkspaceEvidenceV2 存在重复 ConnectorSpec.part_number")
        harness_ids = [h.harness_id for h in self.inventory]
        if len(harness_ids) != len(set(harness_ids)):
            raise ValueError("WorkspaceEvidenceV2 存在重复 harness_id")

    def board_map(self) -> dict[str, BoardArtifactV2]:
        return {b.board_id: b for b in self.boards}

    def get_board(self, board_id: str) -> BoardArtifactV2:
        for board in self.boards:
            if board.board_id == board_id:
                return board
        raise KeyError(f"工作区不存在板卡 {board_id!r}")

    def connector_catalog_map(self) -> dict[str, ConnectorSpec]:
        return {c.part_number: c for c in self.connectors}

    def inventory_map(self) -> dict[str, HarnessTopologyV2]:
        return {h.harness_id: h for h in self.inventory}

    def get_harness(self, harness_id: str) -> HarnessTopologyV2:
        for harness in self.inventory:
            if harness.harness_id == harness_id:
                return harness
        raise KeyError(f"工作区不存在库存线束 {harness_id!r}")

    def find_view(
        self,
        part_number: str,
        face: str,
        key_orientation: str,
        reference_edge: str = "left",
    ) -> ViewTransform | None:
        spec = self.connector_catalog_map().get(part_number)
        if spec is None:
            return None
        return spec.find_view(face, key_orientation, reference_edge=reference_edge)
