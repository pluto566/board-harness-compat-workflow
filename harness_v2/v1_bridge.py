"""Lossless projection from V1 M1/M2 VerifiedEvidence, Order and legacy cases into V2 contracts.

This module reads V1 objects in-memory without mutating any V1 files or breaking V1's
read-once TOCTOU guarantee.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any

from harness.evidence import FOOTPRINT, HEADER, HOUSING, Endpoint, Stock, VerifiedEvidence, verify_evidence
from harness.orders import Order, migrate_case, normalize_order
from harness.snapshot import (
    ROLE_TABLE,
    ROOT,
    ConfirmationRequired,
    Issue,
    export_paths,
    inventory_path,
    json_object,
    read_bytes,
)

from .contracts import (
    BoardArtifactV2,
    BoardConnectorV2,
    BoardPinV2,
    CavitySpec,
    ConductorV2,
    ConnectorSpec,
    CostModel,
    ElectricalAttr,
    HarnessEndV2,
    HarnessTopologyV2,
    KeyingSpec,
    LockConstraint,
    TargetSpec,
    TerminalRef,
    ViewTransform,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from .io_utils import ConfirmationRequiredV2, IssueV2, manifest_id

# JST XH 4-pin datasheet geometry (docs/connector-jst-xh4.md, pitch = 2.50 mm = 2500 um).
_JST_XH4_PITCH_UM = 2500
_JST_XH4_PAD_X_UM = {
    "1": 3750,
    "2": 1250,
    "3": -1250,
    "4": -3750,
}
_V1_WIRE_COLORS = {
    1: "red",
    2: "blue",
    3: "green",
    4: "black",
}


def _issue_from_v1(issue: Issue) -> IssueV2:
    return IssueV2(code=issue.code, source=issue.source, detail=issue.detail, severity="ERROR")


def _build_v1_views(v1_evidence: VerifiedEvidence) -> dict[str, tuple[ViewTransform, ...]]:
    grouped: dict[tuple[str, str, str], list[tuple[int, int, str]]] = defaultdict(list)
    for (part, face, orient, pos_from_left), view in v1_evidence.views.items():
        grouped[(part, face, orient)].append((pos_from_left, view.cavity, view.source))

    by_part: dict[str, list[ViewTransform]] = defaultdict(list)
    for (part, face, orient), entries in sorted(grouped.items()):
        entries.sort(key=lambda item: item[0])
        cavity_order = tuple(str(cav) for _, cav, _ in entries)
        sources = "; ".join(dict.fromkeys(src for _, _, src in entries if src))
        by_part[part].append(
            ViewTransform(
                part_number=part,
                face=face,
                key_orientation=orient,
                cavity_order=cavity_order,
                reference_edge="left",
                row_count=1,
                mirrored=face in ("solder_side", "wire_side"),
                rotation_deg=0,
                source=sources,
            )
        )
    return {part: tuple(items) for part, items in by_part.items()}


def _build_v1_connectors(v1_evidence: VerifiedEvidence) -> tuple[ConnectorSpec, ...]:
    views_by_part = _build_v1_views(v1_evidence)
    cavities = tuple(
        CavitySpec(
            cavity_id=str(i),
            default_pad=str(i),
            row=1,
            col=i,
            x_um=_JST_XH4_PAD_X_UM[str(i)],
            y_um=0,
            rated_current_ma=3000,
            min_awg=22,
            max_awg=30,
            max_crimps=1,
            mechanical_only=False,
        )
        for i in (1, 2, 3, 4)
    )
    keying = KeyingSpec(
        keying_code="XH-4",
        key_feature="boss_right",
        polarized=True,
        anti_reverse=True,
        symmetric_ambiguous=False,
        mating_series=("XH",),
    )
    header = ConnectorSpec(
        part_number=HEADER,
        manufacturer="JST",
        series="XH",
        gender="header",
        mounting="tht_vertical",
        pitch_um=_JST_XH4_PITCH_UM,
        rows=1,
        circuits=4,
        cavities=cavities,
        keying=keying,
        mating_parts=(HOUSING,),
        terminal_parts=("SXH-001T-P0.6",),
        footprint_aliases=(FOOTPRINT,),
        rated_voltage_mv=250000,
        rated_current_ma=3000,
        views=views_by_part.get(HEADER, ()),
        evidence_tier="datasheet_verified",
        citations=(
            "docs/connector-jst-xh4.md",
            "https://www.jst-mfg.com/product/pdf/eng/eXH.pdf p.2 + p.5",
        ),
    )
    housing = ConnectorSpec(
        part_number=HOUSING,
        manufacturer="JST",
        series="XH",
        gender="housing",
        mounting="cable_free",
        pitch_um=_JST_XH4_PITCH_UM,
        rows=1,
        circuits=4,
        cavities=cavities,
        keying=keying,
        mating_parts=(HEADER,),
        terminal_parts=("SXH-001T-P0.6",),
        footprint_aliases=(),
        rated_voltage_mv=250000,
        rated_current_ma=3000,
        views=views_by_part.get(HOUSING, ()),
        evidence_tier="datasheet_verified",
        citations=(
            "docs/connector-jst-xh4.md",
            "https://www.jst-mfg.com/product/pdf/eng/eXH.pdf p.4",
        ),
    )
    return (header, housing)


def _board_logic_voltage_mv(endpoints: tuple[Endpoint, ...]) -> int | None:
    for ep in endpoints:
        if ep.signal == "PWR" and ep.voltage_mv is not None:
            return ep.voltage_mv
    return None


def _project_electrical(ep: Endpoint, board_voltage_mv: int | None) -> ElectricalAttr:
    if ep.signal == "PWR":
        bus_group = "PWR_3V3" if ep.voltage_mv == 3300 else f"PWR_{ep.voltage_mv}MV"
        return ElectricalAttr(
            bus_group=bus_group,
            protocol="PWR",
            role=ep.power_role or "sink",
            voltage_nom_mv=ep.voltage_mv,
            voltage_min_mv=ep.voltage_mv,
            voltage_max_mv=ep.voltage_mv,
            max_tolerant_mv=ep.voltage_mv,
            current_ma=None,
            isolation_domain="ISO0",
            signal_name=ep.signal,
            direction=ep.direction,
        )
    if ep.signal == "GND":
        return ElectricalAttr(
            bus_group="GND_SYS",
            protocol="GND",
            role="gnd",
            voltage_nom_mv=0,
            voltage_min_mv=0,
            voltage_max_mv=0,
            max_tolerant_mv=0,
            current_ma=None,
            isolation_domain="ISO0",
            signal_name=ep.signal,
            direction=ep.direction,
        )
    if ep.signal == "TX":
        return ElectricalAttr(
            bus_group="UART0",
            protocol="UART",
            role="tx",
            voltage_nom_mv=board_voltage_mv,
            voltage_min_mv=0 if board_voltage_mv is not None else None,
            voltage_max_mv=board_voltage_mv,
            max_tolerant_mv=board_voltage_mv,
            current_ma=None,
            isolation_domain="ISO0",
            pull_type="push_pull",
            signal_name=ep.signal,
            direction=ep.direction,
        )
    if ep.signal == "RX":
        return ElectricalAttr(
            bus_group="UART0",
            protocol="UART",
            role="rx",
            voltage_nom_mv=board_voltage_mv,
            voltage_min_mv=0 if board_voltage_mv is not None else None,
            voltage_max_mv=board_voltage_mv,
            max_tolerant_mv=board_voltage_mv,
            current_ma=None,
            isolation_domain="ISO0",
            signal_name=ep.signal,
            direction=ep.direction,
        )
    return ElectricalAttr(
        bus_group=ep.signal,
        protocol="CUSTOM",
        role=ep.direction or "bidir_pp",
        voltage_nom_mv=board_voltage_mv,
        isolation_domain="ISO0",
        signal_name=ep.signal,
        direction=ep.direction,
    )


def _project_board_pin(ep: Endpoint, board_voltage_mv: int | None) -> BoardPinV2:
    export, netlist, _ = export_paths(ep.board)
    device_pin_num = ep.device_pin.split(".", 1)[1] if "." in ep.device_pin else ep.device_pin
    sources: dict[str, str] = {
        "pin_table": ep.source,
        "connector": ep.connector_source,
        "pad_net": f"{export}#pcbComponents[J1].pads[{ep.pad}]",
        "net_member": f"{netlist}#({ep.net}) J1.{ep.pad} / {ep.device_pin}",
        "role": f"{ROLE_TABLE}#u1_pins.{device_pin_num}",
    }
    if ep.power_role:
        sources["power_role"] = f"{ROLE_TABLE}#power.{ep.board}"
    return BoardPinV2(
        board_id=ep.board,
        connector_ref="J1",
        cavity_id=str(ep.cavity),
        pad_id=ep.pad,
        net_name=ep.net,
        electrical=_project_electrical(ep, board_voltage_mv),
        device_pins=(ep.device_pin,),
        pin_names=(ep.pin_name,),
        series_components=(),
        x_um=None,
        y_um=None,
        sources=tuple(sorted(sources.items())),
    )


def _board_metadata(board_id: str) -> tuple[str, str, str]:
    if board_id == "mainA":
        return ("main", "A", "host")
    if board_id.startswith("subB"):
        return ("subB", board_id.removeprefix("sub"), "daughter")
    return (board_id, "rev1", "daughter")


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
