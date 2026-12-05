"""Complex realistic engineering benchmark scenario factory for V2 testing and CLI demos.

All scenarios returned by this module explicitly carry `evidence_tier="synthetic_benchmark"`
to strictly distinguish synthetic stress benchmarks from real JLCEDA verified exports
(M1/M2 `eda_verified`).
"""

from __future__ import annotations

from collections.abc import Callable

from harness_v2.contracts import (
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
from harness_v2.io_utils import manifest_id

SYNTHETIC_TIER = "synthetic_benchmark"


def _make_rect_connector_pair(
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


def _pin(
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
            ("pin_table", f"cases/v2/scenarios.py#{board_id}.{conn_ref}.{cavity}"),
            ("evidence_tier", SYNTHETIC_TIER),
        ),
    )


def _board(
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


def _pwr(group: str, mv: int, role: str, ma: int, sig: str = "PWR") -> ElectricalAttr:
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


def _gnd(group: str = "GND_SYS", ma: int | None = None) -> ElectricalAttr:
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


def _uart(bus: str, role: str, mv: int = 3300) -> ElectricalAttr:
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


def _spi(bus: str, role: str, mv: int = 3300) -> ElectricalAttr:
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


def _i2c(bus: str, role: str, mv: int = 3300) -> ElectricalAttr:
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


def _can(bus: str, role: str, mv: int = 5000) -> ElectricalAttr:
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


def _shield() -> ElectricalAttr:
    return ElectricalAttr(
        bus_group="SHIELD",
        protocol="SHIELD",
        role="shield",
        voltage_nom_mv=0,
        isolation_domain="CHASSIS",
        signal_name="SHIELD",
        direction="shield",
    )


def _nc() -> ElectricalAttr:
    return ElectricalAttr(
        bus_group="NC",
        protocol="NC",
        role="nc",
        isolation_domain="ISO0",
        signal_name="NC",
        direction="nc",
    )


# ---------------------------------------------------------------------------
# Scenario 1: industrial_16pin_mixed (2x8 Micro-Fit 3.0 industrial controller)
# ---------------------------------------------------------------------------


def industrial_16pin_mixed() -> tuple[WorkspaceEvidenceV2, WorkOrderV2]:
    """2x8 dual-row 16-pin mixed 24V/5V/3.3V, 3xGND, SPI+UART+CAN, NC & S0 burn risk."""
    hdr, hsg = _make_rect_connector_pair(
        header_part="43045-1600",
        housing_part="43025-1600",
        manufacturer="Molex",
        series="Micro-Fit 3.0",
        pitch_um=3000,
        rows=2,
        cols=8,
        keying_code="MF3-2x8",
        key_feature="latch_top_center",
        terminal_part="43030-0007",
        rated_current_ma=5000,
        rated_voltage_mv=600000,
        min_awg=20,
        max_awg=24,
        footprint_alias="Molex_MicroFit3_2x08_P3.00mm",
        citation="Molex Micro-Fit 3.0 Datasheet (synthetic benchmark model)",
    )

    host_pins = (
        _pin("plc_host_r2", "J101", "1", "V24_A", _pwr("PWR_24V", 24000, "source", 2500, "PWR_24V"), "U_PWR1.1", "24V_OUTA"),
        _pin("plc_host_r2", "J101", "2", "V24_B", _pwr("PWR_24V", 24000, "source", 2500, "PWR_24V"), "U_PWR1.2", "24V_OUTB"),
        _pin("plc_host_r2", "J101", "3", "V5_BUS", _pwr("PWR_5V", 5000, "source", 1500, "PWR_5V"), "U_REG5.3", "5V_OUT"),
        _pin("plc_host_r2", "J101", "4", "V3V3_IO", _pwr("PWR_3V3", 3300, "source", 500, "PWR_3V3"), "U_LDO3.2", "3V3_OUT"),
        _pin("plc_host_r2", "J101", "5", "GND", _gnd("GND_SYS", 2500), "U_PWR1.4", "GND"),
        _pin("plc_host_r2", "J101", "6", "GND", _gnd("GND_SYS", 2500), "U_PWR1.5", "GND"),
        _pin("plc_host_r2", "J101", "7", "GND", _gnd("GND_SYS", 1500), "U_MCU1.12", "GND"),
        _pin("plc_host_r2", "J101", "8", "SPI1_SCK", _spi("SPI1", "sclk_out"), "U_MCU1.30", "PA5_SCK", series_components=("R101(33R)",)),
        _pin("plc_host_r2", "J101", "9", "SPI1_MOSI", _spi("SPI1", "mosi_out"), "U_MCU1.31", "PA7_MOSI", series_components=("R102(33R)",)),
        _pin("plc_host_r2", "J101", "10", "SPI1_MISO", _spi("SPI1", "miso_in"), "U_MCU1.32", "PA6_MISO", series_components=("R103(33R)",)),
        _pin("plc_host_r2", "J101", "11", "SPI1_CS_N", _spi("SPI1", "cs_out"), "U_MCU1.33", "PA4_CS", series_components=("R104(33R)",)),
        _pin("plc_host_r2", "J101", "12", "UART0_TX", _uart("UART0", "tx"), "U_MCU1.42", "PA9_TX"),
        _pin("plc_host_r2", "J101", "13", "UART0_RX", _uart("UART0", "rx"), "U_MCU1.43", "PA10_RX"),
        _pin("plc_host_r2", "J101", "14", "CAN0_H", _can("CAN0", "can_h"), "U_CAN1.7", "CANH", series_components=("L101(CMC)",)),
        _pin("plc_host_r2", "J101", "15", "CAN0_L", _can("CAN0", "can_l"), "U_CAN1.6", "CANL", series_components=("L101(CMC)",)),
        _pin("plc_host_r2", "J101", "16", "NC_16", _nc(), "NC", "NC"),
    )

    def _daughter_pins(bid: str, *, swap_io: bool = False, legacy_hv_shift: bool = False) -> tuple[BoardPinV2, ...]:
        if legacy_hv_shift:
            # Historical revision where pin 1 is 3.3V and pin 4 is 24V (S0 burn if mis-mated!)
            p1 = _pin(bid, "J101", "1", "V3V3_IO", _pwr("PWR_3V3", 3300, "sink", 500, "PWR_3V3"), "U_MCU2.1", "VDD_3V3")
            p2 = _pin(bid, "J101", "2", "GND", _gnd("GND_SYS", 2500), "U_MCU2.2", "GND")
            p3 = _pin(bid, "J101", "3", "V5_BUS", _pwr("PWR_5V", 5000, "sink", 1500, "PWR_5V"), "U_CAN2.3", "VCC_5V")
            p4 = _pin(bid, "J101", "4", "V24_IN", _pwr("PWR_24V", 24000, "sink", 2500, "PWR_24V"), "U_DC2.1", "VIN_24V")
        else:
            p1 = _pin(bid, "J101", "1", "V24_A", _pwr("PWR_24V", 24000, "sink", 2500, "PWR_24V"), "U_DC2.1", "VIN_24V_A")
            p2 = _pin(bid, "J101", "2", "V24_B", _pwr("PWR_24V", 24000, "sink", 2500, "PWR_24V"), "U_DC2.2", "VIN_24V_B")
            p3 = _pin(bid, "J101", "3", "V5_BUS", _pwr("PWR_5V", 5000, "sink", 1500, "PWR_5V"), "U_CAN2.3", "VCC_5V")
            p4 = _pin(bid, "J101", "4", "V3V3_IO", _pwr("PWR_3V3", 3300, "sink", 500, "PWR_3V3"), "U_MCU2.1", "VDD_3V3")
        p9 = _pin(bid, "J101", "9", "SPI1_MISO" if swap_io else "SPI1_MOSI", _spi("SPI1", "miso_out" if swap_io else "mosi_in"), "U_MCU2.20", "MISO" if swap_io else "MOSI")
        p10 = _pin(bid, "J101", "10", "SPI1_MOSI" if swap_io else "SPI1_MISO", _spi("SPI1", "mosi_in" if swap_io else "miso_out"), "U_MCU2.21", "MOSI" if swap_io else "MISO")
        p12 = _pin(bid, "J101", "12", "UART0_TX" if swap_io else "UART0_RX", _uart("UART0", "tx" if swap_io else "rx"), "U_MCU2.42", "TX" if swap_io else "RX")
        p13 = _pin(bid, "J101", "13", "UART0_RX" if swap_io else "UART0_TX", _uart("UART0", "rx" if swap_io else "tx"), "U_MCU2.43", "RX" if swap_io else "TX")
        p14 = _pin(bid, "J101", "14", "CAN0_L" if swap_io else "CAN0_H", _can("CAN0", "can_l" if swap_io else "can_h"), "U_CAN2.6", "CANL" if swap_io else "CANH")
        p15 = _pin(bid, "J101", "15", "CAN0_H" if swap_io else "CAN0_L", _can("CAN0", "can_h" if swap_io else "can_l"), "U_CAN2.7", "CANH" if swap_io else "CANL")
        return (
            p1, p2, p3, p4,
            _pin(bid, "J101", "5", "GND", _gnd("GND_SYS", 2500), "U_DC2.4", "GND"),
            _pin(bid, "J101", "6", "GND", _gnd("GND_SYS", 2500), "U_DC2.5", "GND"),
            _pin(bid, "J101", "7", "GND", _gnd("GND_SYS", 1500), "U_MCU2.12", "GND"),
            _pin(bid, "J101", "8", "SPI1_SCK", _spi("SPI1", "sclk_in"), "U_MCU2.19", "SCK"),
            p9, p10,
            _pin(bid, "J101", "11", "SPI1_CS_N", _spi("SPI1", "cs_in"), "U_MCU2.22", "CS_N"),
            p12, p13, p14, p15,
            _pin(bid, "J101", "16", "NC_16", _nc(), "NC", "NC"),
        )

    b_host = _board("plc_host_r2", "plc_host", "r2", "host", "J101", hdr.part_number, hdr.footprint_aliases[0], host_pins)
    b_v1 = _board("io_module_v1", "io_module", "v1", "daughter", "J101", hdr.part_number, hdr.footprint_aliases[0], _daughter_pins("io_module_v1", swap_io=False))
    b_v2 = _board("io_module_v2", "io_module", "v2", "daughter", "J101", hdr.part_number, hdr.footprint_aliases[0], _daughter_pins("io_module_v2", swap_io=True))
    b_leg = _board("io_module_legacy_s0", "io_module", "legacy", "daughter", "J101", hdr.part_number, hdr.footprint_aliases[0], _daughter_pins("io_module_legacy_s0", legacy_hv_shift=True))

    ends = (
        HarnessEndV2("A", hsg.part_number, "MF3-2x8", "plc_host_r2", "J101", 16),
        HarnessEndV2("B", hsg.part_number, "MF3-2x8", "target", "J101", 16),
    )
    colors = {
        1: ("red", 20, 4000, "PWR_24V", None),
        2: ("red-white", 20, 4000, "PWR_24V", None),
        3: ("orange", 22, 3000, "PWR_5V", None),
        4: ("yellow", 24, 2000, "PWR_3V3", None),
        5: ("black", 20, 4000, "GND", None),
        6: ("black", 20, 4000, "GND", None),
        7: ("black", 22, 3000, "GND", None),
        8: ("green", 24, 1500, "SPI1_SCK", None),
        9: ("emerald", 24, 1500, "SPI1_MOSI", None),
        10: ("mint", 24, 1500, "SPI1_MISO", None),
        11: ("teal", 24, 1500, "SPI1_CS", None),
        12: ("blue", 24, 1500, "UART0_TX", None),
        13: ("cyan", 24, 1500, "UART0_RX", None),
        14: ("amber", 24, 1500, "CAN0_H", "TP_CAN0"),
        15: ("purple", 24, 1500, "CAN0_L", "TP_CAN0"),
    }
    conds_std = tuple(
        ConductorV2(
            conductor_id=f"W{i:02d}",
            terminals=(
                TerminalRef("A", str(i), "J101", "43030-0007"),
                TerminalRef("B", str(i), "J101", "43030-0007"),
            ),
            awg=awg,
            rated_current_ma=ma,
            length_mm=350,
            twisted_pair_group=tp,
            wire_color=clr,
            signal_hint=hint,
        )
        for i, (clr, awg, ma, hint, tp) in colors.items()
    )
    # Second stock harness matching io_module_legacy_s0 (triggers S0 24V->3.3V burn on io_module_v2!)
    legacy_b_map = {1: "4", 2: "5", 3: "3", 4: "1", 5: "2"}
    conds_leg = tuple(
        ConductorV2(
            conductor_id=f"W{i:02d}",
            terminals=(
                TerminalRef("A", str(i), "J101", "43030-0007"),
                TerminalRef("B", legacy_b_map.get(i, str(i)), "J101", "43030-0007"),
            ),
            awg=awg,
            rated_current_ma=ma,
            length_mm=350,
            twisted_pair_group=tp,
            wire_color=clr,
            signal_hint=hint,
        )
        for i, (clr, awg, ma, hint, tp) in colors.items()
    )

    h_std = HarnessTopologyV2("H16_STD", ends, conds_std, "synthetic:H16_STD", "unmeasured", stock_qty=24, unit_cost_cents=1850)
    h_leg = HarnessTopologyV2("H16_LEGACY_CROSS", ends, conds_leg, "synthetic:H16_LEGACY_CROSS", "unmeasured", stock_qty=6, unit_cost_cents=1600)

    ws_id = manifest_id({"scenario": "industrial_16pin_mixed", "boards": [b_host.artifact_id, b_v1.artifact_id, b_v2.artifact_id, b_leg.artifact_id]})
    workspace = WorkspaceEvidenceV2(
        snapshot_id=ws_id,
        source="synthetic_benchmark/industrial_16pin_mixed",
        boards=(b_host, b_v1, b_v2, b_leg),
        connectors=(hdr, hsg),
        inventory=(h_std, h_leg),
        protected_signals=frozenset({"PWR", "GND"}),
        scope="design_connectivity",
        evidence_tier=SYNTHETIC_TIER,
        trust_verified=False,
    )
    order = WorkOrderV2(
        order_id="SCEN-16P-MIXED",
        host_board_id="plc_host_r2",
        host_connector_ref="J101",
        host_end_id="A",
        targets=(
            TargetSpec("io_module_v2", "J101", "B", "required", "default", "plc_host_r2", "J101"),
            TargetSpec("io_module_v1", "J101", "B", "optional", "default", "plc_host_r2", "J101"),
            TargetSpec("io_module_legacy_s0", "J101", "B", "optional", "default", "plc_host_r2", "J101"),
        ),
        inventory_mode="candidate_pool",
        candidate_harnesses=("H16_STD", "H16_LEGACY_CROSS"),
        movable_ends=frozenset({"B"}),
        locks=(
            LockConstraint(kind="physical", end_id="B", connector_ref="J101", cavities=("1", "2"), source="order", quote="24V 电源针 1/2 禁动"),
            LockConstraint(kind="empty", end_id="B", connector_ref="J101", cavities=("16",), source="order", quote="16 脚保留空孔禁插"),
        ),
        protected_signals=frozenset({"PWR", "GND"}),
        cost_model=CostModel(objective="min_moves"),
        top_k=2,
        title="16针2x8工业控制板混合电源/SPI/UART/CAN改针与S0误插审查",
        source="cases/v2/scenarios.py#industrial_16pin_mixed",
    )
    return workspace, order


# ---------------------------------------------------------------------------
# Scenario 2: y_branch_dual_daughter (1-to-2 Y-branch harness)
# ---------------------------------------------------------------------------


def y_branch_dual_daughter() -> tuple[WorkspaceEvidenceV2, WorkOrderV2]:
    """One-to-two Y-branch harness: host 6-pin splits shared PWR+GND and 2 UARTs to 2 daughters."""
    hdr6, hsg6 = _make_rect_connector_pair(
        header_part="B6B-XH-A",
        housing_part="XHP-6",
        manufacturer="JST",
        series="XH",
        pitch_um=2500,
        rows=1,
        cols=6,
        keying_code="XH-6",
        key_feature="boss_right",
        terminal_part="SXH-001T-P0.6",
        rated_current_ma=3000,
        rated_voltage_mv=250000,
        min_awg=22,
        max_awg=28,
        footprint_alias="JST_XH_B6B-XH-A_1x06_P2.50mm",
        citation="JST XH 6-pin Datasheet (synthetic benchmark model)",
    )
    hdr4, hsg4 = _make_rect_connector_pair(
        header_part="B4B-XH-A",
        housing_part="XHP-4",
        manufacturer="JST",
        series="XH",
        pitch_um=2500,
        rows=1,
        cols=4,
        keying_code="XH-4",
        key_feature="boss_right",
        terminal_part="SXH-001T-P0.6",
        rated_current_ma=3000,
        rated_voltage_mv=250000,
        min_awg=22,
        max_awg=28,
        footprint_alias="JST_XH_B4B-XH-A_1x04_P2.50mm",
        citation="JST XH 4-pin Datasheet (synthetic benchmark model)",
    )

    b_host = _board(
        "gateway_main",
        "gateway",
        "r1",
        "host",
        "J1",
        hdr6.part_number,
        hdr6.footprint_aliases[0],
        (
            _pin("gateway_main", "J1", "1", "V5_BUS", _pwr("PWR_5V", 5000, "source", 2000, "PWR_5V"), "U1.1", "5V_OUT"),
            _pin("gateway_main", "J1", "2", "GND", _gnd("GND_SYS", 2000), "U1.2", "GND"),
            _pin("gateway_main", "J1", "3", "UART1_TX", _uart("UART1", "tx"), "U1.10", "U1_TX"),
            _pin("gateway_main", "J1", "4", "UART1_RX", _uart("UART1", "rx"), "U1.11", "U1_RX"),
            _pin("gateway_main", "J1", "5", "UART2_TX", _uart("UART2", "tx"), "U1.14", "U2_TX"),
            _pin("gateway_main", "J1", "6", "UART2_RX", _uart("UART2", "rx"), "U1.15", "U2_RX"),
        ),
    )
    b_d1 = _board(
        "sensor_node_a",
        "sensor_node",
        "v1",
        "daughter",
        "J1",
        hdr4.part_number,
        hdr4.footprint_aliases[0],
        (
            _pin("sensor_node_a", "J1", "1", "V5_BUS", _pwr("PWR_5V", 5000, "sink", 800, "PWR_5V"), "U2.1", "VIN_5V"),
            _pin("sensor_node_a", "J1", "2", "GND", _gnd("GND_SYS", 800), "U2.2", "GND"),
            _pin("sensor_node_a", "J1", "3", "UART1_RX", _uart("UART1", "rx"), "U2.5", "RXD"),
            _pin("sensor_node_a", "J1", "4", "UART1_TX", _uart("UART1", "tx"), "U2.6", "TXD"),
        ),
    )
    b_d2 = _board(
        "actuator_node_b",
        "actuator_node",
        "v2",
        "daughter",
        "J1",
        hdr4.part_number,
        hdr4.footprint_aliases[0],
        (
            _pin("actuator_node_b", "J1", "1", "V5_BUS", _pwr("PWR_5V", 5000, "sink", 900, "PWR_5V"), "U3.1", "VIN_5V"),
            _pin("actuator_node_b", "J1", "2", "GND", _gnd("GND_SYS", 900), "U3.2", "GND"),
            _pin("actuator_node_b", "J1", "3", "UART2_RX", _uart("UART2", "rx"), "U3.5", "RXD"),
            _pin("actuator_node_b", "J1", "4", "UART2_TX", _uart("UART2", "tx"), "U3.6", "TXD"),
        ),
    )

    ends = (
        HarnessEndV2("A", hsg6.part_number, "XH-6", "gateway_main", "J1", 6),
        HarnessEndV2("B1", hsg4.part_number, "XH-4", "sensor_node_a", "J1", 4),
        HarnessEndV2("B2", hsg4.part_number, "XH-4", "actuator_node_b", "J1", 4),
    )
    conductors = (
        ConductorV2(
            "W_PWR",
            (TerminalRef("A", "1", "J1"), TerminalRef("B1", "1", "J1"), TerminalRef("B2", "1", "J1")),
            awg=22,
            rated_current_ma=3000,
            length_mm=300,
            wire_color="red",
            signal_hint="PWR_5V",
        ),
        ConductorV2(
            "W_GND",
            (TerminalRef("A", "2", "J1"), TerminalRef("B1", "2", "J1"), TerminalRef("B2", "2", "J1")),
            awg=22,
            rated_current_ma=3000,
            length_mm=300,
            wire_color="black",
            signal_hint="GND",
        ),
        ConductorV2(
            "W_U1_TX",
            (TerminalRef("A", "3", "J1"), TerminalRef("B1", "3", "J1")),
            awg=24,
            rated_current_ma=1500,
            length_mm=280,
            wire_color="blue",
            signal_hint="UART1_TX",
        ),
        ConductorV2(
            "W_U1_RX",
            (TerminalRef("A", "4", "J1"), TerminalRef("B1", "4", "J1")),
            awg=24,
            rated_current_ma=1500,
            length_mm=280,
            wire_color="green",
            signal_hint="UART1_RX",
        ),
        # Deliberately crossed on B2 so actuator_node_b requires a 2-cycle repin on B2
        ConductorV2(
            "W_U2_TX",
            (TerminalRef("A", "5", "J1"), TerminalRef("B2", "4", "J1")),
            awg=24,
            rated_current_ma=1500,
            length_mm=320,
            wire_color="orange",
            signal_hint="UART2_TX",
        ),
        ConductorV2(
            "W_U2_RX",
            (TerminalRef("A", "6", "J1"), TerminalRef("B2", "3", "J1")),
            awg=24,
            rated_current_ma=1500,
            length_mm=320,
            wire_color="purple",
            signal_hint="UART2_RX",
        ),
    )
    h_y = HarnessTopologyV2("H_Y_DUAL_01", ends, conductors, "synthetic:H_Y_DUAL_01", "unmeasured", stock_qty=10, unit_cost_cents=920)
    ws_id = manifest_id({"scenario": "y_branch_dual_daughter", "boards": [b_host.artifact_id, b_d1.artifact_id, b_d2.artifact_id]})
    workspace = WorkspaceEvidenceV2(
        snapshot_id=ws_id,
        source="synthetic_benchmark/y_branch_dual_daughter",
        boards=(b_host, b_d1, b_d2),
        connectors=(hdr6, hsg6, hdr4, hsg4),
        inventory=(h_y,),
        protected_signals=frozenset({"PWR", "GND"}),
        scope="design_connectivity",
        evidence_tier=SYNTHETIC_TIER,
        trust_verified=False,
    )
    order = WorkOrderV2(
        order_id="SCEN-Y-BRANCH",
        host_board_id="gateway_main",
        host_connector_ref="J1",
        host_end_id="A",
        targets=(
            TargetSpec("sensor_node_a", "J1", "B1", "required", "default", "gateway_main", "J1"),
            TargetSpec("actuator_node_b", "J1", "B2", "required", "default", "gateway_main", "J1"),
        ),
        inventory_mode="specific",
        candidate_harnesses=("H_Y_DUAL_01",),
        movable_ends=frozenset({"B1", "B2"}),
        protected_signals=frozenset({"PWR", "GND"}),
        cost_model=CostModel(objective="min_moves"),
        top_k=1,
        title="一对二Y型分支线束共地供电与双路独立UART改针审查",
        source="cases/v2/scenarios.py#y_branch_dual_daughter",
    )
    return workspace, order


# ---------------------------------------------------------------------------
# Scenario 3: both_end_weighted_repin (A cost x3 vs B cost x1, multi-stock)
# ---------------------------------------------------------------------------


def both_end_weighted_repin() -> tuple[WorkspaceEvidenceV2, WorkOrderV2]:
    """Both ends movable with A-end cost 300 vs B-end cost 100 and 3 candidate stock harnesses."""
    hdr8, hsg8 = _make_rect_connector_pair(
        header_part="B8B-PH-K-S",
        housing_part="PHR-8",
        manufacturer="JST",
        series="PH",
        pitch_um=2000,
        rows=1,
        cols=8,
        keying_code="PH-8",
        key_feature="side_ribs_top",
        terminal_part="SPH-002T-P0.5S",
        rated_current_ma=2000,
        rated_voltage_mv=100000,
        min_awg=24,
        max_awg=28,
        footprint_alias="JST_PH_B8B-PH-K_1x08_P2.00mm",
        citation="JST PH 8-pin Datasheet (synthetic benchmark model)",
    )

    b_host = _board(
        "ctrl_host",
        "ctrl_host",
        "r1",
        "host",
        "J1",
        hdr8.part_number,
        hdr8.footprint_aliases[0],
        (
            _pin("ctrl_host", "J1", "1", "V5_BUS", _pwr("PWR_5V", 5000, "source", 1200, "PWR_5V"), "U1.1", "5V"),
            _pin("ctrl_host", "J1", "2", "GND", _gnd("GND_SYS", 1200), "U1.2", "GND"),
            _pin("ctrl_host", "J1", "3", "UART0_TX", _uart("UART0", "tx"), "U1.3", "TX"),
            _pin("ctrl_host", "J1", "4", "UART0_RX", _uart("UART0", "rx"), "U1.4", "RX"),
            _pin("ctrl_host", "J1", "5", "SPI0_SCK", _spi("SPI0", "sclk_out"), "U1.5", "SCK"),
            _pin("ctrl_host", "J1", "6", "SPI0_MOSI", _spi("SPI0", "mosi_out"), "U1.6", "MOSI"),
            _pin("ctrl_host", "J1", "7", "SPI0_MISO", _spi("SPI0", "miso_in"), "U1.7", "MISO"),
            _pin("ctrl_host", "J1", "8", "SPI0_CS_N", _spi("SPI0", "cs_out"), "U1.8", "CS_N"),
        ),
    )
    b_target = _board(
        "servo_drive_v2",
        "servo_drive",
        "v2",
        "daughter",
        "J1",
        hdr8.part_number,
        hdr8.footprint_aliases[0],
        (
            _pin("servo_drive_v2", "J1", "1", "V5_BUS", _pwr("PWR_5V", 5000, "sink", 1200, "PWR_5V"), "U2.1", "5V"),
            _pin("servo_drive_v2", "J1", "2", "GND", _gnd("GND_SYS", 1200), "U2.2", "GND"),
            _pin("servo_drive_v2", "J1", "3", "UART0_RX", _uart("UART0", "rx"), "U2.3", "RX"),
            _pin("servo_drive_v2", "J1", "4", "UART0_TX", _uart("UART0", "tx"), "U2.4", "TX"),
            _pin("servo_drive_v2", "J1", "5", "SPI0_SCK", _spi("SPI0", "sclk_in"), "U2.5", "SCK"),
            _pin("servo_drive_v2", "J1", "6", "SPI0_MOSI", _spi("SPI0", "mosi_in"), "U2.6", "MOSI"),
            _pin("servo_drive_v2", "J1", "7", "SPI0_MISO", _spi("SPI0", "miso_out"), "U2.7", "MISO"),
            _pin("servo_drive_v2", "J1", "8", "SPI0_CS_N", _spi("SPI0", "cs_in"), "U2.8", "CS_N"),
        ),
    )

    ends = (
        HarnessEndV2("A", hsg8.part_number, "PH-8", "ctrl_host", "J1", 8),
        HarnessEndV2("B", hsg8.part_number, "PH-8", "servo_drive_v2", "J1", 8),
    )
    wcolors = {1: "red", 2: "black", 3: "blue", 4: "green", 5: "yellow", 6: "orange", 7: "purple", 8: "brown"}

    def _mk_h(hid: str, b_order: tuple[int, ...], stock: int, cents: int) -> HarnessTopologyV2:
        conds = tuple(
            ConductorV2(
                f"W{i}",
                (TerminalRef("A", str(i), "J1"), TerminalRef("B", str(b_order[i - 1]), "J1")),
                awg=24,
                rated_current_ma=2000,
                length_mm=250,
                wire_color=wcolors[i],
            )
            for i in range(1, 9)
        )
        return HarnessTopologyV2(hid, ends, conds, f"synthetic:{hid}", "unmeasured", stock_qty=stock, unit_cost_cents=cents)

    # H8_STOCK_A: 4 pins swapped on B (3<->4 and 6<->7); lock B:3,4 forces A-end repin (expensive) + B-end repin
    h_a = _mk_h("H8_STOCK_A", (1, 2, 4, 3, 5, 7, 6, 8), stock=20, cents=480)
    # H8_STOCK_B: only 6<->7 swapped on B (2 moves on cheap B end => cost 200)
    h_b = _mk_h("H8_STOCK_B", (1, 2, 3, 4, 5, 7, 6, 8), stock=15, cents=520)
    # H8_STOCK_C: 3<->4 swapped on locked B:3,4 => must swap on expensive A end (2 moves x 300 = 600)
    h_c = _mk_h("H8_STOCK_C", (1, 2, 4, 3, 5, 6, 7, 8), stock=8, cents=450)

    ws_id = manifest_id({"scenario": "both_end_weighted_repin", "boards": [b_host.artifact_id, b_target.artifact_id]})
    workspace = WorkspaceEvidenceV2(
        snapshot_id=ws_id,
        source="synthetic_benchmark/both_end_weighted_repin",
        boards=(b_host, b_target),
        connectors=(hdr8, hsg8),
        inventory=(h_a, h_b, h_c),
        protected_signals=frozenset({"PWR", "GND"}),
        scope="design_connectivity",
        evidence_tier=SYNTHETIC_TIER,
        trust_verified=False,
    )
    order = WorkOrderV2(
        order_id="SCEN-BOTH-END-WT",
        host_board_id="ctrl_host",
        host_connector_ref="J1",
        host_end_id="A",
        targets=(TargetSpec("servo_drive_v2", "J1", "B", "required", "default", "ctrl_host", "J1"),),
        inventory_mode="candidate_pool",
        candidate_harnesses=("H8_STOCK_A", "H8_STOCK_B", "H8_STOCK_C"),
        movable_ends=frozenset({"A", "B"}),
        locks=(
            LockConstraint(kind="physical", end_id="B", connector_ref="J1", cavities=("3", "4"), source="order", quote="B端3/4脚点胶锁定不可动"),
        ),
        protected_signals=frozenset({"PWR", "GND"}),
        cost_model=CostModel(
            repin_default_cost=100,
            end_weights=(("A", 300), ("B", 100)),
            objective="min_cost",
        ),
        top_k=3,
        title="双端加权改针（A端代价x3 / B端代价x1）与多库存线束自动优选",
        source="cases/v2/scenarios.py#both_end_weighted_repin",
    )
    return workspace, order


# ---------------------------------------------------------------------------
# Scenario 4: high_density_40pin_benchmark (40-pin 2x20 IDC industrial backplane)
# ---------------------------------------------------------------------------


def high_density_40pin_benchmark() -> tuple[WorkspaceEvidenceV2, WorkOrderV2]:
    """40-pin 2x20 IDC backplane stress benchmark with upper/lower bus rows, empty locks & partial population."""
    hdr40, hsg40 = _make_rect_connector_pair(
        header_part="IDC-2x20-SHROUDED",
        housing_part="IDC-2x20-FC",
        manufacturer="Amphenol",
        series="IDC 2.54mm",
        pitch_um=2540,
        rows=2,
        cols=20,
        keying_code="IDC-2x20-KEY",
        key_feature="center_notch_top",
        terminal_part="IDC-CONTACT-26AWG",
        rated_current_ma=3000,
        rated_voltage_mv=250000,
        min_awg=24,
        max_awg=28,
        footprint_alias="IDC-Header_2x20_P2.54mm_Vertical",
        citation="IEC 60603-13 / 2x20 IDC Box Header (synthetic benchmark model)",
    )

    # Pinout blueprint: 1..20 (Row 1) & 21..40 (Row 2)
    host_defs: list[tuple[str, str, ElectricalAttr, str, str]] = [
        # 1..4: 4x 12V PWR
        ("1", "V12_A", _pwr("PWR_12V", 12000, "source", 2000, "PWR_12V"), "U_BP.1", "12V_A"),
        ("2", "V12_B", _pwr("PWR_12V", 12000, "source", 2000, "PWR_12V"), "U_BP.2", "12V_B"),
        ("3", "V12_C", _pwr("PWR_12V", 12000, "source", 2000, "PWR_12V"), "U_BP.3", "12V_C"),
        ("4", "V12_D", _pwr("PWR_12V", 12000, "source", 2000, "PWR_12V"), "U_BP.4", "12V_D"),
        # 5..8: 4x 5V PWR
        ("5", "V5_A", _pwr("PWR_5V", 5000, "source", 1500, "PWR_5V"), "U_BP.5", "5V_A"),
        ("6", "V5_B", _pwr("PWR_5V", 5000, "source", 1500, "PWR_5V"), "U_BP.6", "5V_B"),
        ("7", "V5_C", _pwr("PWR_5V", 5000, "source", 1500, "PWR_5V"), "U_BP.7", "5V_C"),
        ("8", "V5_D", _pwr("PWR_5V", 5000, "source", 1500, "PWR_5V"), "U_BP.8", "5V_D"),
        # 9..10: 2x 3.3V PWR
        ("9", "V3V3_A", _pwr("PWR_3V3", 3300, "source", 800, "PWR_3V3"), "U_BP.9", "3V3_A"),
        ("10", "V3V3_B", _pwr("PWR_3V3", 3300, "source", 800, "PWR_3V3"), "U_BP.10", "3V3_B"),
        # 11..18: 8x GND return pins
        ("11", "GND", _gnd("GND_SYS", 2000), "U_BP.11", "GND1"),
        ("12", "GND", _gnd("GND_SYS", 2000), "U_BP.12", "GND2"),
        ("13", "GND", _gnd("GND_SYS", 2000), "U_BP.13", "GND3"),
        ("14", "GND", _gnd("GND_SYS", 2000), "U_BP.14", "GND4"),
        ("15", "GND", _gnd("GND_SYS", 1500), "U_BP.15", "GND5"),
        ("16", "GND", _gnd("GND_SYS", 1500), "U_BP.16", "GND6"),
        ("17", "GND", _gnd("GND_SYS", 1500), "U_BP.17", "GND7"),
        ("18", "GND", _gnd("GND_SYS", 1500), "U_BP.18", "GND8"),
        # 19..22: SPI0
        ("19", "SPI0_SCK", _spi("SPI0", "sclk_out"), "U_SOC.A1", "SPI0_SCK"),
        ("20", "SPI0_MOSI", _spi("SPI0", "mosi_out"), "U_SOC.A2", "SPI0_MOSI"),
        ("21", "SPI0_MISO", _spi("SPI0", "miso_in"), "U_SOC.A3", "SPI0_MISO"),
        ("22", "SPI0_CS_N", _spi("SPI0", "cs_out"), "U_SOC.A4", "SPI0_CS_N"),
        # 23..26: SPI1
        ("23", "SPI1_SCK", _spi("SPI1", "sclk_out"), "U_SOC.B1", "SPI1_SCK"),
        ("24", "SPI1_MOSI", _spi("SPI1", "mosi_out"), "U_SOC.B2", "SPI1_MOSI"),
        ("25", "SPI1_MISO", _spi("SPI1", "miso_in"), "U_SOC.B3", "SPI1_MISO"),
        ("26", "SPI1_CS_N", _spi("SPI1", "cs_out"), "U_SOC.B4", "SPI1_CS_N"),
        # 27..30: UART0 & UART1
        ("27", "UART0_TX", _uart("UART0", "tx"), "U_SOC.C1", "U0_TX"),
        ("28", "UART0_RX", _uart("UART0", "rx"), "U_SOC.C2", "U0_RX"),
        ("29", "UART1_TX", _uart("UART1", "tx"), "U_SOC.C3", "U1_TX"),
        ("30", "UART1_RX", _uart("UART1", "rx"), "U_SOC.C4", "U1_RX"),
        # 31..34: I2C0 & I2C1
        ("31", "I2C0_SCL", _i2c("I2C0", "scl"), "U_SOC.D1", "I2C0_SCL"),
        ("32", "I2C0_SDA", _i2c("I2C0", "sda"), "U_SOC.D2", "I2C0_SDA"),
        ("33", "I2C1_SCL", _i2c("I2C1", "scl"), "U_SOC.D3", "I2C1_SCL"),
        ("34", "I2C1_SDA", _i2c("I2C1", "sda"), "U_SOC.D4", "I2C1_SDA"),
        # 35..36: CAN0 diff pair
        ("35", "CAN0_H", _can("CAN0", "can_h"), "U_CAN.7", "CANH"),
        ("36", "CAN0_L", _can("CAN0", "can_l"), "U_CAN.6", "CANL"),
        # 37: SHIELD
        ("37", "CHASSIS_SHIELD", _shield(), "SH1.1", "SHIELD"),
        # 38..40: NC empty cavities (39, 40 locked empty)
        ("38", "NC_38", _nc(), "NC", "NC"),
        ("39", "NC_39", _nc(), "NC", "NC"),
        ("40", "NC_40", _nc(), "NC", "NC"),
    ]

    def _complement(e: ElectricalAttr) -> ElectricalAttr:
        if e.protocol == "PWR":
            return _pwr(e.bus_group, e.voltage_nom_mv or 3300, "sink", e.current_ma or 500, e.signal_name)
        if e.protocol == "UART":
            return _uart(e.bus_group, "rx" if e.role == "tx" else "tx", e.voltage_nom_mv or 3300)
        if e.protocol == "SPI":
            swap = {"sclk_out": "sclk_in", "mosi_out": "mosi_in", "miso_in": "miso_out", "cs_out": "cs_in"}
            return _spi(e.bus_group, swap[e.role], e.voltage_nom_mv or 3300)
        return e

    host_pins = tuple(_pin("backplane_host_r3", "J200", c, n, e, dp, pn) for c, n, e, dp, pn in host_defs)
    v1_pins = tuple(_pin("compute_blade_v1", "J200", c, n, _complement(e), dp.replace("U_BP", "U_BL").replace("U_SOC", "U_CPU"), pn) for c, n, e, dp, pn in host_defs)

    # compute_blade_v2: 3-cycle permutation on SPI1 (23->24->25->23) + 2-cycle on UART1 (29<->30)
    v2_remap = {"23": "24", "24": "25", "25": "23", "29": "30", "30": "29"}
    v2_defs_by_cav: dict[str, tuple[str, ElectricalAttr, str, str]] = {}
    for c, n, e, dp, pn in host_defs:
        target_c = v2_remap.get(c, c)
        v2_defs_by_cav[target_c] = (n, _complement(e), dp.replace("U_BP", "U_BL").replace("U_SOC", "U_CPU"), pn)
    v2_pins = tuple(
        _pin("compute_blade_v2", "J200", str(i), *v2_defs_by_cav[str(i)])
        for i in range(1, 41)
    )

    b_host = _board("backplane_host_r3", "backplane", "r3", "host", "J200", hdr40.part_number, hdr40.footprint_aliases[0], host_pins)
    b_v1 = _board("compute_blade_v1", "compute_blade", "v1", "daughter", "J200", hdr40.part_number, hdr40.footprint_aliases[0], v1_pins)
    b_v2 = _board("compute_blade_v2", "compute_blade", "v2", "daughter", "J200", hdr40.part_number, hdr40.footprint_aliases[0], v2_pins)

    ends = (
        HarnessEndV2("A", hsg40.part_number, "IDC-2x20-KEY", "backplane_host_r3", "J200", 40),
        HarnessEndV2("B", hsg40.part_number, "IDC-2x20-KEY", "target", "J200", 40),
    )
    # Partially populated 37-wire harness (cavities 38, 39, 40 unpopulated)
    conds = []
    for i in range(1, 38):
        _, net_name, attr, _, _ = host_defs[i - 1]
        color = "red" if attr.protocol == "PWR" else ("black" if attr.protocol == "GND" else ("silver" if attr.protocol == "SHIELD" else "blue"))
        conds.append(
            ConductorV2(
                conductor_id=f"W{i:02d}",
                terminals=(TerminalRef("A", str(i), "J200"), TerminalRef("B", str(i), "J200")),
                awg=24 if attr.protocol in ("PWR", "GND") else 26,
                rated_current_ma=3000 if attr.protocol in ("PWR", "GND") else 1500,
                length_mm=450,
                twisted_pair_group="TP_CAN0" if attr.protocol == "CAN" else None,
                shield_of="CAN0" if attr.protocol == "SHIELD" else None,
                wire_color=color,
                signal_hint=net_name,
            )
        )
    h40 = HarnessTopologyV2("H40_PARTIAL_37W", ends, tuple(conds), "synthetic:H40_PARTIAL_37W", "unmeasured", stock_qty=5, unit_cost_cents=4200)
    ws_id = manifest_id({"scenario": "high_density_40pin_benchmark", "boards": [b_host.artifact_id, b_v1.artifact_id, b_v2.artifact_id]})
    workspace = WorkspaceEvidenceV2(
        snapshot_id=ws_id,
        source="synthetic_benchmark/high_density_40pin_benchmark",
        boards=(b_host, b_v1, b_v2),
        connectors=(hdr40, hsg40),
        inventory=(h40,),
        protected_signals=frozenset({"PWR", "GND"}),
        scope="design_connectivity",
        evidence_tier=SYNTHETIC_TIER,
        trust_verified=False,
    )
    order = WorkOrderV2(
        order_id="SCEN-40P-IDC",
        host_board_id="backplane_host_r3",
        host_connector_ref="J200",
        host_end_id="A",
        targets=(
            TargetSpec("compute_blade_v2", "J200", "B", "required", "default", "backplane_host_r3", "J200"),
            TargetSpec("compute_blade_v1", "J200", "B", "optional", "default", "backplane_host_r3", "J200"),
        ),
        inventory_mode="specific",
        candidate_harnesses=("H40_PARTIAL_37W",),
        movable_ends=frozenset({"B"}),
        locks=(
            LockConstraint(kind="empty", end_id="B", connector_ref="J200", cavities=("39", "40"), source="order", quote="防呆空孔 39/40 禁插"),
            LockConstraint(kind="physical", end_id="B", connector_ref="J200", cavities=("37",), source="order", quote="屏蔽针 37 锁定不动"),
        ),
        protected_signals=frozenset({"PWR", "GND"}),
        cost_model=CostModel(objective="min_moves"),
        top_k=1,
        title="40针2x20 IDC高密工业背板（37线部分装针+3-cycle/2-cycle改针基准）",
        source="cases/v2/scenarios.py#high_density_40pin_benchmark",
    )
    return workspace, order


# ---------------------------------------------------------------------------
# Scenario 5: fleet_set_cover_matrix (2 hosts x 6 daughters x 5 harnesses + S0)
# ---------------------------------------------------------------------------


def fleet_set_cover_matrix() -> tuple[WorkspaceEvidenceV2, WorkOrderV2]:
    """2 hosts x 6 daughter revisions x 5 stock harnesses with S0 mis-mating & minimal SKU Set Cover."""
    hdr6, hsg6 = _make_rect_connector_pair(
        header_part="B6B-XH-A",
        housing_part="XHP-6",
        manufacturer="JST",
        series="XH",
        pitch_um=2500,
        rows=1,
        cols=6,
        keying_code="XH-6",
        key_feature="boss_right",
        terminal_part="SXH-001T-P0.6",
        rated_current_ma=3000,
        rated_voltage_mv=250000,
        min_awg=22,
        max_awg=28,
        footprint_alias="JST_XH_B6B-XH-A_1x06_P2.50mm",
        citation="JST XH 6-pin Datasheet (synthetic benchmark model)",
    )

    def _host_pins(bid: str, v_mv: int) -> tuple[BoardPinV2, ...]:
        return (
            _pin(bid, "J1", "1", f"PWR_{v_mv}MV", _pwr(f"PWR_{v_mv}MV", v_mv, "source", 1500, "PWR"), "U1.1", "PWR"),
            _pin(bid, "J1", "2", "GND", _gnd("GND_SYS", 1500), "U1.2", "GND"),
            _pin(bid, "J1", "3", "UART_TX", _uart("UART0", "tx"), "U1.3", "TX"),
            _pin(bid, "J1", "4", "UART_RX", _uart("UART0", "rx"), "U1.4", "RX"),
            _pin(bid, "J1", "5", "I2C_SCL", _i2c("I2C0", "scl"), "U1.5", "SCL"),
            _pin(bid, "J1", "6", "I2C_SDA", _i2c("I2C0", "sda"), "U1.6", "SDA"),
        )

    b_h1 = _board("host_gen1", "host_fleet", "gen1", "host", "J1", hdr6.part_number, hdr6.footprint_aliases[0], _host_pins("host_gen1", 5000))
    b_h2 = _board("host_gen2", "host_fleet", "gen2", "host", "J1", hdr6.part_number, hdr6.footprint_aliases[0], _host_pins("host_gen2", 12000))

    # 6 daughter revisions:
    # r1, r2: 5V family (r1 straight, r2 I2C swapped -> both matched by HF_01/HF_04)
    # r3, r4: 5V UART swapped family (matched by HF_02)
    # r5, r6: 12V family with PWR/GND relocated to pins 6/5 (S0 burn if plugged with 5V straight harness!)
    def _sub_board(bid: str, rev: str, layout: list[tuple[str, str, ElectricalAttr]]) -> BoardArtifactV2:
        pins = tuple(_pin(bid, "J1", c, net, attr, f"U2.{c}", net) for c, net, attr in layout)
        return _board(bid, "sub_fleet", rev, "daughter", "J1", hdr6.part_number, hdr6.footprint_aliases[0], pins)

    b_r1 = _sub_board("sub_r1", "r1", [("1", "PWR_5000MV", _pwr("PWR_5000MV", 5000, "sink", 800)), ("2", "GND", _gnd()), ("3", "UART_RX", _uart("UART0", "rx")), ("4", "UART_TX", _uart("UART0", "tx")), ("5", "I2C_SCL", _i2c("I2C0", "scl")), ("6", "I2C_SDA", _i2c("I2C0", "sda"))])
    b_r2 = _sub_board("sub_r2", "r2", [("1", "PWR_5000MV", _pwr("PWR_5000MV", 5000, "sink", 800)), ("2", "GND", _gnd()), ("3", "UART_RX", _uart("UART0", "rx")), ("4", "UART_TX", _uart("UART0", "tx")), ("5", "I2C_SCL", _i2c("I2C0", "scl")), ("6", "I2C_SDA", _i2c("I2C0", "sda"))])
    b_r3 = _sub_board("sub_r3", "r3", [("1", "PWR_5000MV", _pwr("PWR_5000MV", 5000, "sink", 800)), ("2", "GND", _gnd()), ("3", "UART_TX", _uart("UART0", "tx")), ("4", "UART_RX", _uart("UART0", "rx")), ("5", "I2C_SCL", _i2c("I2C0", "scl")), ("6", "I2C_SDA", _i2c("I2C0", "sda"))])
    b_r4 = _sub_board("sub_r4", "r4", [("1", "PWR_5000MV", _pwr("PWR_5000MV", 5000, "sink", 800)), ("2", "GND", _gnd()), ("3", "UART_TX", _uart("UART0", "tx")), ("4", "UART_RX", _uart("UART0", "rx")), ("5", "I2C_SDA", _i2c("I2C0", "sda")), ("6", "I2C_SCL", _i2c("I2C0", "scl"))])
    b_r5 = _sub_board("sub_r5", "r5", [("1", "I2C_SCL", _i2c("I2C0", "scl")), ("2", "I2C_SDA", _i2c("I2C0", "sda")), ("3", "UART_RX", _uart("UART0", "rx")), ("4", "UART_TX", _uart("UART0", "tx")), ("5", "GND", _gnd()), ("6", "PWR_12000MV", _pwr("PWR_12000MV", 12000, "sink", 1000))])
    b_r6 = _sub_board("sub_r6", "r6", [("1", "I2C_SCL", _i2c("I2C0", "scl")), ("2", "I2C_SDA", _i2c("I2C0", "sda")), ("3", "UART_RX", _uart("UART0", "rx")), ("4", "UART_TX", _uart("UART0", "tx")), ("5", "GND", _gnd()), ("6", "PWR_12000MV", _pwr("PWR_12000MV", 12000, "sink", 1000))])

    ends = (
        HarnessEndV2("A", hsg6.part_number, "XH-6", "host", "J1", 6),
        HarnessEndV2("B", hsg6.part_number, "XH-6", "target", "J1", 6),
    )
    clr = {1: "red", 2: "black", 3: "blue", 4: "green", 5: "yellow", 6: "white"}

    def _mk_hf(hid: str, b_order: tuple[int, ...], stock: int, cents: int) -> HarnessTopologyV2:
        conds = tuple(
            ConductorV2(
                f"W{i}",
                (TerminalRef("A", str(i), "J1"), TerminalRef("B", str(b_order[i - 1]), "J1")),
                awg=22,
                rated_current_ma=3000,
                length_mm=220,
                wire_color=clr[i],
            )
            for i in range(1, 7)
        )
        return HarnessTopologyV2(hid, ends, conds, f"synthetic:{hid}", "unmeasured", stock_qty=stock, unit_cost_cents=cents)

    hf_01 = _mk_hf("HF_01", (1, 2, 3, 4, 5, 6), 50, 420)  # covers host_gen1 -> r1, r2
    hf_02 = _mk_hf("HF_02", (1, 2, 4, 3, 5, 6), 30, 450)  # covers host_gen1 -> r3
    hf_03 = _mk_hf("HF_03", (6, 5, 3, 4, 1, 2), 25, 480)  # covers host_gen2 -> r5, r6 (12V reversed!)
    hf_04 = _mk_hf("HF_04", (1, 2, 4, 3, 6, 5), 18, 460)  # covers host_gen1 -> r4
    hf_05 = _mk_hf("HF_05", (2, 1, 3, 4, 5, 6), 10, 410)  # legacy reversed PWR/GND -> S0 hazard on all!

    all_boards = (b_h1, b_h2, b_r1, b_r2, b_r3, b_r4, b_r5, b_r6)
    ws_id = manifest_id({"scenario": "fleet_set_cover_matrix", "boards": [b.artifact_id for b in all_boards]})
    workspace = WorkspaceEvidenceV2(
        snapshot_id=ws_id,
        source="synthetic_benchmark/fleet_set_cover_matrix",
        boards=all_boards,
        connectors=(hdr6, hsg6),
        inventory=(hf_01, hf_02, hf_03, hf_04, hf_05),
        protected_signals=frozenset({"PWR", "GND"}),
        scope="design_connectivity",
        evidence_tier=SYNTHETIC_TIER,
        trust_verified=False,
    )
    order = WorkOrderV2(
        order_id="SCEN-FLEET-COVER",
        host_board_id="host_gen1",
        host_connector_ref="J1",
        host_end_id="A",
        targets=(
            TargetSpec("sub_r1", "J1", "B", "required", "gen1_5v", "host_gen1", "J1"),
            TargetSpec("sub_r2", "J1", "B", "required", "gen1_5v", "host_gen1", "J1"),
            TargetSpec("sub_r3", "J1", "B", "optional", "gen1_5v", "host_gen1", "J1"),
            TargetSpec("sub_r4", "J1", "B", "optional", "gen1_5v", "host_gen1", "J1"),
            TargetSpec("sub_r5", "J1", "B", "optional", "gen2_12v", "host_gen2", "J1"),
            TargetSpec("sub_r6", "J1", "B", "optional", "gen2_12v", "host_gen2", "J1"),
        ),
        inventory_mode="auto_select",
        candidate_harnesses=("HF_01", "HF_02", "HF_03", "HF_04", "HF_05"),
        movable_ends=frozenset({"B"}),
        protected_signals=frozenset({"PWR", "GND"}),
        cost_model=CostModel(objective="min_cost"),
        top_k=3,
        title="2主板x6子板x5库存线束全量兼容矩阵、S0烧板误插与最小SKU线束族覆盖",
        source="cases/v2/scenarios.py#fleet_set_cover_matrix",
    )
    return workspace, order


SCENARIO_BUILDERS: dict[str, Callable[[], tuple[WorkspaceEvidenceV2, WorkOrderV2]]] = {
    "industrial_16pin_mixed": industrial_16pin_mixed,
    "y_branch_dual_daughter": y_branch_dual_daughter,
    "both_end_weighted_repin": both_end_weighted_repin,
    "high_density_40pin_benchmark": high_density_40pin_benchmark,
    "fleet_set_cover_matrix": fleet_set_cover_matrix,
}


def list_scenarios() -> tuple[str, ...]:
    """Return canonical tuple of available synthetic benchmark scenario names."""
    return tuple(SCENARIO_BUILDERS.keys())


def load_scenario(name: str) -> tuple[WorkspaceEvidenceV2, WorkOrderV2]:
    """Build and return `(WorkspaceEvidenceV2, WorkOrderV2)` for a named benchmark scenario."""
    if name not in SCENARIO_BUILDERS:
        valid = ", ".join(sorted(SCENARIO_BUILDERS))
        raise KeyError(f"未知场景 {name!r}，可选场景：{valid}")
    return SCENARIO_BUILDERS[name]()
