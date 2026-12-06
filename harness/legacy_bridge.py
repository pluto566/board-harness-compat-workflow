"""Lossless projection from V1 M1/M2 VerifiedEvidence, Order and legacy cases into V2 contracts.

This module reads V1 objects in-memory without mutating any V1 files or breaking V1's
read-once TOCTOU guarantee.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .legacy.evidence import FOOTPRINT, HEADER, HOUSING, Stock, VerifiedEvidence, verify_evidence
from .legacy.orders import Order, migrate_case, normalize_order
from .legacy.snapshot import (
    ROOT,
    ConfirmationRequired,
    Issue,
    export_paths,
    inventory_path,
    json_object,
    read_bytes,
)

from ._legacy_bridge_parts import (
    _V1_WIRE_COLORS,
    _board_logic_voltage_mv,
    _board_metadata,
    _build_v1_connectors,
    _issue_from_v1,
    _project_board_pin,
)
from .contracts import (
    BoardArtifactV2,
    BoardConnectorV2,
    ConductorV2,
    CostModel,
    HarnessEndV2,
    HarnessTopologyV2,
    LockConstraint,
    TargetSpec,
    TerminalRef,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from .io_utils import ConfirmationRequiredV2, manifest_id


def _project_board(board_id: str, v1_evidence: VerifiedEvidence) -> BoardArtifactV2:
    endpoints = v1_evidence.endpoints[board_id]
    proof = v1_evidence.board_proofs[board_id]
    board_voltage_mv = _board_logic_voltage_mv(endpoints)
    pins = tuple(_project_board_pin(ep, board_voltage_mv) for ep in endpoints)
    connector = BoardConnectorV2(
        board_id=board_id,
        connector_ref="J1",
        part_number=HEADER,
        footprint_name=FOOTPRINT,
        pins=pins,
        layer="top",
        rotation_deg=0,
        x_um=0,
        y_um=0,
        geometry_verified=True,
        evidence_tier="eda_verified",
        source=f"{export_paths(board_id)[0]}#pcbComponents[J1]",
    )
    nets_sorted = tuple((net, tuple(sorted(members))) for net, members in sorted(proof.nets.items()))
    digests_sorted = tuple(sorted(proof.digests.items()))
    artifact_id = manifest_id(
        {
            "board_id": board_id,
            "source": v1_evidence.source,
            "digests": dict(digests_sorted),
            "nets": {net: list(members) for net, members in nets_sorted},
        }
    )
    family, revision, role = _board_metadata(board_id)
    adapter = "jlceda-v1-eda-run" if v1_evidence.source == "eda-run/1" else "jlceda-v1-dev-snapshot"
    return BoardArtifactV2(
        artifact_id=artifact_id,
        board_id=board_id,
        family=family,
        revision=revision,
        role=role,
        source_adapter=adapter,
        evidence_tier="eda_verified",
        connectors=(connector,),
        nets=nets_sorted,
        digests=digests_sorted,
        editor_version=None,
        project_identity=(("snapshot_id", v1_evidence.snapshot_id),),
    )


def _project_stock(stock: Stock) -> HarnessTopologyV2:
    ends = (
        HarnessEndV2(
            end_id="A",
            housing_part=HOUSING,
            keying_code="XH-4",
            board_slot="mainA",
            connector_ref="J1",
            circuits=4,
        ),
        HarnessEndV2(
            end_id="B",
            housing_part=HOUSING,
            keying_code="XH-4",
            board_slot="target",
            connector_ref="J1",
            circuits=4,
        ),
    )
    conductors = tuple(
        ConductorV2(
            conductor_id=wire.wire_id,
            terminals=(
                TerminalRef(end_id="A", cavity_id=str(wire.a_cavity), connector_ref="J1"),
                TerminalRef(end_id="B", cavity_id=str(wire.b_cavity), connector_ref="J1"),
            ),
            awg=22,
            rated_current_ma=3000,
            length_mm=200,
            repin_cost_weight=100,
            wire_color=_V1_WIRE_COLORS.get(wire.a_cavity, ""),
        )
        for wire in stock.wires
    )
    return HarnessTopologyV2(
        harness_id=stock.harness_id,
        ends=ends,
        conductors=conductors,
        source=f"{inventory_path(stock.harness_id)} / {stock.source}",
        continuity_tier="unmeasured",
    )


def project_v1_evidence(v1_evidence: VerifiedEvidence) -> WorkspaceEvidenceV2:
    """Losslessly project an already-verified V1 VerifiedEvidence into WorkspaceEvidenceV2."""
    boards = tuple(_project_board(board_id, v1_evidence) for board_id in v1_evidence.endpoints)
    connectors = _build_v1_connectors(v1_evidence)
    inventory = tuple(_project_stock(stock) for _, stock in sorted(v1_evidence.inventory.items()))
    return WorkspaceEvidenceV2(
        snapshot_id=v1_evidence.snapshot_id,
        source=v1_evidence.source,
        boards=boards,
        connectors=connectors,
        inventory=inventory,
        protected_signals=v1_evidence.protected_signals,
        scope="design_connectivity",
        continuity_measurements=(),
        evidence_tier="eda_verified",
        trust_verified=True,
    )


def load_v1_workspace(
    root: Path = ROOT,
    *,
    trusted_id: str | None = None,
    snapshot_path: Path | None = None,
) -> WorkspaceEvidenceV2:
    """Verify M1 or M2 evidence via V1 gate and return a projected WorkspaceEvidenceV2."""
    verified = verify_evidence(root=root, trusted_id=trusted_id, snapshot_path=snapshot_path)
    if isinstance(verified, Issue):
        raise ConfirmationRequiredV2(_issue_from_v1(verified))
    return project_v1_evidence(verified)


def project_v1_order(
    v1_order: Order,
    *,
    order_id: str = "v1-order",
    protected_signals: frozenset[str] = frozenset({"PWR", "GND"}),
    source: str = "order",
    title: str = "",
    raw_text: str = "",
    explicit_physical_locks: dict[str, set[int]] | None = None,
) -> WorkOrderV2:
    """Losslessly project a normalized V1 Order into WorkOrderV2."""
    targets = tuple(
        TargetSpec(
            board_id=board_id,
            connector_ref="J1",
            end_id="B",
            requirement="required",
            compat_group="default",
            host_board_id="mainA",
            host_connector_ref="J1",
        )
        for board_id in v1_order.targets
    )
    visual_by_end: dict[str, set[int]] = {"A": set(), "B": set()}
    locks: list[LockConstraint] = []
    for ref in v1_order.visual_locks:
        visual_by_end[ref.end].add(ref.cavity)
        locks.append(
            LockConstraint(
                kind="visual",
                end_id=ref.end,
                connector_ref="J1",
                part_number=ref.part_number,
                face=ref.face,
                key_orientation=ref.key_orientation,
                reference_edge="left",
                position=ref.position_from_left,
                row=1,
                resolved_cavity=str(ref.cavity),
                source=ref.source,
            )
        )
    for end_id, end_locks in (("A", v1_order.locks_a), ("B", v1_order.locks_b)):
        if explicit_physical_locks is not None:
            phys = sorted(explicit_physical_locks.get(end_id, set()))
        else:
            phys = sorted(set(end_locks) - visual_by_end[end_id])
        if phys:
            locks.append(
                LockConstraint(
                    kind="physical",
                    end_id=end_id,
                    connector_ref="J1",
                    cavities=tuple(str(c) for c in phys),
                    source=source,
                )
            )
    return WorkOrderV2(
        order_id=order_id,
        host_board_id="mainA",
        host_connector_ref="J1",
        host_end_id="A",
        targets=targets,
        inventory_mode="specific",
        candidate_harnesses=(v1_order.stock.harness_id,),
        movable_ends=frozenset({"B"}) if v1_order.move_b else frozenset(),
        locks=tuple(locks),
        protected_signals=protected_signals,
        allow_fix_miswired_protected=False,
        max_moved=v1_order.max_moved,
        cost_model=CostModel(objective="min_moves"),
        top_k=1,
        title=title,
        raw_text=raw_text,
        source=source,
    )


def project_v1_draft_order(
    draft: dict[str, Any],
    v1_evidence: VerifiedEvidence,
    *,
    order_id: str = "v1-draft",
    source: str = "order",
    legacy: bool = False,
) -> WorkOrderV2:
    """Validate a V1 structured draft or legacy case dict and project it to WorkOrderV2."""
    try:
        normalized_draft = migrate_case(draft, v1_evidence, source) if legacy else draft
        v1_order = normalize_order(normalized_draft, v1_evidence, source)
    except ConfirmationRequired as exc:
        raise ConfirmationRequiredV2(_issue_from_v1(exc.issue)) from exc
    explicit_phys: dict[str, set[int]] = {"A": set(), "B": set()}
    for entry in normalized_draft.get("locks", []):
        explicit_phys[entry["end"]].update(entry["cavities"])
    title = str(draft.get("title") or "") if legacy else ""
    raw_text = str(draft.get("work_order") or "") if legacy else ""
    return project_v1_order(
        v1_order,
        order_id=str(draft.get("id") or order_id) if legacy else order_id,
        protected_signals=v1_evidence.protected_signals,
        source=source,
        title=title,
        raw_text=raw_text,
        explicit_physical_locks=explicit_phys,
    )


def load_v1_case_order(
    case_path: Path | str,
    v1_evidence: VerifiedEvidence | None = None,
    *,
    root: Path = ROOT,
) -> tuple[WorkspaceEvidenceV2, WorkOrderV2, dict[str, Any]]:
    """Load a legacy case JSON (e.g. cases/case01_reuse.json) into V2 workspace + order + expected."""
    if v1_evidence is None:
        verified = verify_evidence(root=root)
        if isinstance(verified, Issue):
            raise ConfirmationRequiredV2(_issue_from_v1(verified))
        v1_evidence = verified
    rel = Path(case_path).as_posix()
    try:
        case_data = json_object(read_bytes(root, rel), rel)
    except ConfirmationRequired as exc:
        raise ConfirmationRequiredV2(_issue_from_v1(exc.issue)) from exc
    workspace = project_v1_evidence(v1_evidence)
    order = project_v1_draft_order(
        case_data,
        v1_evidence,
        order_id=str(case_data.get("id") or Path(rel).stem),
        source=rel,
        legacy=True,
    )
    expected = dict(case_data.get("expected") or {})
    return workspace, order, expected
