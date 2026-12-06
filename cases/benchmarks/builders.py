"""Shared connector, pin, board, and electrical builder helpers for synthetic benchmarks."""

from __future__ import annotations

from harness.contracts import (
    BoardArtifactV2,
    BoardConnectorV2,
    BoardPinV2,
    CavitySpec,
    ConnectorSpec,
    ElectricalAttr,
    KeyingSpec,
    ViewTransform,
)
from harness.io_utils import manifest_id

SYNTHETIC_TIER = "synthetic_benchmark"


def make_rect_connector_pair(
    *,
    header_part: str,
    housing_part: str,
    manufacturer: str,
    series: str,
    pitch_um: int,
    rows: int,
    cols: int,
    keying_code: str,
    key_feature: str,
    terminal_part: str,
    rated_current_ma: int,
    rated_voltage_mv: int,
    min_awg: int,
    max_awg: int,
    footprint_alias: str,
    citation: str,
) -> tuple[ConnectorSpec, ConnectorSpec]:
    """Create paired board header + wire housing ConnectorSpecs with all 4 deterministic views."""
    circuits = rows * cols
    cavities: list[CavitySpec] = []
    row_orders: list[list[str]] = [[] for _ in range(rows)]
    idx = 0
    for r in range(1, rows + 1):
        for c in range(1, cols + 1):
            idx += 1
            cid = str(idx)
            row_orders[r - 1].append(cid)
            cavities.append(
                CavitySpec(
                    cavity_id=cid,
                    default_pad=cid,
                    row=r,
                    col=c,
                    x_um=(c - 1) * pitch_um,
                    y_um=(r - 1) * pitch_um,
                    rated_current_ma=rated_current_ma,
                    min_awg=min_awg,
                    max_awg=max_awg,
                    max_crimps=1,
                )
            )

    mating_order = tuple(c for row in row_orders for c in row)
    wire_order = tuple(c for row in row_orders for c in reversed(row))

    def _views(part: str) -> tuple[ViewTransform, ...]:
        return (
            ViewTransform(
                part_number=part,
                face="mating_face",
                key_orientation=key_feature,
                cavity_order=mating_order,
                reference_edge="left",
                row_count=rows,
                mirrored=False,
                source=f"{citation} (mating_face)",
            ),
            ViewTransform(
                part_number=part,
                face="wire_side",
                key_orientation=f"{key_feature}_mirrored",
                cavity_order=wire_order,
                reference_edge="left",
                row_count=rows,
                mirrored=True,
                source=f"{citation} (wire_side mirror)",
            ),
            ViewTransform(
                part_number=part,
                face="mounting_surface",
                key_orientation=key_feature,
                cavity_order=mating_order,
                reference_edge="left",
                row_count=rows,
                mirrored=False,
                source=f"{citation} (mounting_surface)",
            ),
            ViewTransform(
                part_number=part,
                face="solder_side",
                key_orientation=f"{key_feature}_mirrored",
                cavity_order=wire_order,
                reference_edge="left",
                row_count=rows,
                mirrored=True,
                source=f"{citation} (solder_side mirror)",
            ),
        )

    keying = KeyingSpec(
        keying_code=keying_code,
        key_feature=key_feature,
        polarized=True,
        anti_reverse=True,
        symmetric_ambiguous=False,
        mating_series=(series,),
    )
    header = ConnectorSpec(
        part_number=header_part,
        manufacturer=manufacturer,
        series=series,
        gender="header",
        mounting="tht_vertical",
        pitch_um=pitch_um,
        rows=rows,
        circuits=circuits,
        cavities=tuple(cavities),
        keying=keying,
        mating_parts=(housing_part,),
        terminal_parts=(terminal_part,),
        footprint_aliases=(footprint_alias,),
        rated_voltage_mv=rated_voltage_mv,
        rated_current_ma=rated_current_ma,
        views=_views(header_part),
        evidence_tier=SYNTHETIC_TIER,
        citations=(citation,),
    )
    housing = ConnectorSpec(
        part_number=housing_part,
        manufacturer=manufacturer,
        series=series,
        gender="housing",
        mounting="cable_free",
        pitch_um=pitch_um,
        rows=rows,
        circuits=circuits,
        cavities=tuple(cavities),
        keying=keying,
        mating_parts=(header_part,),
        terminal_parts=(terminal_part,),
        footprint_aliases=(),
        rated_voltage_mv=rated_voltage_mv,
        rated_current_ma=rated_current_ma,
        views=_views(housing_part),
        evidence_tier=SYNTHETIC_TIER,
        citations=(citation,),
    )
    return header, housing


def make_pin(
    board_id: str,
    conn_ref: str,
    cavity: str,
    net: str,
    electrical: ElectricalAttr,
    device_pin: str,
    pin_name: str,
    *,
    series_components: tuple[str, ...] = (),
) -> BoardPinV2:
    return BoardPinV2(
        board_id=board_id,
        connector_ref=conn_ref,
        cavity_id=cavity,
        pad_id=cavity,
        net_name=net,
        electrical=electrical,
        device_pins=(device_pin,),
        pin_names=(pin_name,),
        series_components=series_components,
        sources=(
            ("pin_table", f"cases/benchmarks/builders.py#{board_id}.{conn_ref}.{cavity}"),
            ("evidence_tier", SYNTHETIC_TIER),
        ),
    )


def make_board(
    board_id: str,
    family: str,
    revision: str,
    role: str,
    conn_ref: str,
    part_number: str,
    footprint: str,
    pins: tuple[BoardPinV2, ...],
) -> BoardArtifactV2:
    conn = BoardConnectorV2(
        board_id=board_id,
        connector_ref=conn_ref,
        part_number=part_number,
        footprint_name=footprint,
        pins=pins,
        layer="top",
        rotation_deg=0,
        geometry_verified=True,
        evidence_tier=SYNTHETIC_TIER,
        source=f"synthetic_benchmark:{board_id}:{conn_ref}",
    )
    nets = tuple(
        sorted(
            (p.net_name, tuple(sorted({f"{conn_ref}.{p.pad_id}", *p.device_pins})))
            for p in pins
            if p.electrical.protocol != "NC"
        )
    )
    aid = manifest_id({"scenario_board": board_id, "part": part_number, "pins": [p.to_dict() for p in pins]})
    return BoardArtifactV2(
        artifact_id=aid,
        board_id=board_id,
        family=family,
        revision=revision,
        role=role,
        source_adapter="synthetic_benchmark_factory",
        evidence_tier=SYNTHETIC_TIER,
        connectors=(conn,),
        nets=nets,
    )


def pwr(group: str, mv: int, role: str, ma: int, sig: str = "PWR") -> ElectricalAttr:
    return ElectricalAttr(
        bus_group=group,
        protocol="PWR",
        role=role,
        voltage_nom_mv=mv,
        voltage_min_mv=int(mv * 95 // 100),
        voltage_max_mv=int(mv * 105 // 100),
        max_tolerant_mv=int(mv * 110 // 100),
        current_ma=ma,
        isolation_domain="ISO0",
        signal_name=sig,
        direction="pwr",
    )


def gnd(group: str = "GND_SYS", ma: int | None = None) -> ElectricalAttr:
    return ElectricalAttr(
        bus_group=group,
        protocol="GND",
        role="gnd",
        voltage_nom_mv=0,
        voltage_min_mv=0,
        voltage_max_mv=0,
        max_tolerant_mv=0,
        current_ma=ma,
        isolation_domain="ISO0",
        signal_name="GND",
        direction="gnd",
    )


def uart(bus: str, role: str, mv: int = 3300) -> ElectricalAttr:
    is_tx = role == "tx"
    return ElectricalAttr(
        bus_group=bus,
        protocol="UART",
        role=role,
        voltage_nom_mv=mv,
        voltage_min_mv=0,
        voltage_max_mv=mv,
        max_tolerant_mv=mv,
        isolation_domain="ISO0",
        pull_type="push_pull" if is_tx else None,
        signal_name="TX" if is_tx else "RX",
        direction="out" if is_tx else "in",
    )


def spi(bus: str, role: str, mv: int = 3300) -> ElectricalAttr:
    is_out = role.endswith("_out")
    return ElectricalAttr(
        bus_group=bus,
        protocol="SPI",
        role=role,
        voltage_nom_mv=mv,
        voltage_min_mv=0,
        voltage_max_mv=mv,
        max_tolerant_mv=mv,
        isolation_domain="ISO0",
        active_low=role.startswith("cs_"),
        pull_type="push_pull" if is_out else None,
        signal_name=f"{bus}_{role.upper()}",
        direction="out" if is_out else "in",
    )


def i2c(bus: str, role: str, mv: int = 3300) -> ElectricalAttr:
    return ElectricalAttr(
        bus_group=bus,
        protocol="I2C",
        role=role,
        voltage_nom_mv=mv,
        voltage_min_mv=0,
        voltage_max_mv=mv,
        max_tolerant_mv=mv,
        isolation_domain="ISO0",
        pull_type="open_drain",
        signal_name=f"{bus}_{role.upper()}",
        direction="bidir",
    )


def can(bus: str, role: str, mv: int = 5000) -> ElectricalAttr:
    return ElectricalAttr(
        bus_group=bus,
        protocol="CAN",
        role=role,
        voltage_nom_mv=mv,
        voltage_min_mv=0,
        voltage_max_mv=mv,
        max_tolerant_mv=12000,
        isolation_domain="ISO0",
        diff_pair_id=f"{bus}_DIFF",
        signal_name=role.upper(),
        direction="bidir",
    )


def shield() -> ElectricalAttr:
    return ElectricalAttr(
        bus_group="SHIELD",
        protocol="SHIELD",
        role="shield",
        voltage_nom_mv=0,
        isolation_domain="CHASSIS",
        signal_name="SHIELD",
        direction="shield",
    )


def nc() -> ElectricalAttr:
    return ElectricalAttr(
        bus_group="NC",
        protocol="NC",
        role="nc",
        isolation_domain="ISO0",
        signal_name="NC",
        direction="nc",
    )
