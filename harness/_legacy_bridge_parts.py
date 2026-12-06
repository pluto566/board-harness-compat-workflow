"""Connector, view, electrical, and pin projection helpers for V1->V2 bridge."""

from __future__ import annotations

from collections import defaultdict

from .legacy.evidence import FOOTPRINT, HEADER, HOUSING, Endpoint, VerifiedEvidence
from .legacy.snapshot import ROLE_TABLE, Issue, export_paths

from .contracts import (
    BoardPinV2,
    CavitySpec,
    ConnectorSpec,
    ElectricalAttr,
    KeyingSpec,
    ViewTransform,
)
from .io_utils import IssueV2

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
