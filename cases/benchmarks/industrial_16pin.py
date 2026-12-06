"""Synthetic benchmark scenario 1: 16-pin 2x8 industrial mixed-voltage controller."""

from __future__ import annotations

from harness.contracts import (
    BoardPinV2,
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
from harness.io_utils import manifest_id

from .builders import (
    SYNTHETIC_TIER,
    can,
    gnd,
    make_board,
    make_pin,
    make_rect_connector_pair,
    nc,
    pwr,
    spi,
    uart,
)


def industrial_16pin_mixed() -> tuple[WorkspaceEvidenceV2, WorkOrderV2]:
    """2x8 dual-row 16-pin mixed 24V/5V/3.3V, 3xGND, SPI+UART+CAN, NC & S0 burn risk."""
    hdr, hsg = make_rect_connector_pair(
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
        make_pin("plc_host_r2", "J101", "1", "V24_A", pwr("PWR_24V", 24000, "source", 2500, "PWR_24V"), "U_PWR1.1", "24V_OUTA"),
        make_pin("plc_host_r2", "J101", "2", "V24_B", pwr("PWR_24V", 24000, "source", 2500, "PWR_24V"), "U_PWR1.2", "24V_OUTB"),
        make_pin("plc_host_r2", "J101", "3", "V5_BUS", pwr("PWR_5V", 5000, "source", 1500, "PWR_5V"), "U_REG5.3", "5V_OUT"),
        make_pin("plc_host_r2", "J101", "4", "V3V3_IO", pwr("PWR_3V3", 3300, "source", 500, "PWR_3V3"), "U_LDO3.2", "3V3_OUT"),
        make_pin("plc_host_r2", "J101", "5", "GND", gnd("GND_SYS", 2500), "U_PWR1.4", "GND"),
        make_pin("plc_host_r2", "J101", "6", "GND", gnd("GND_SYS", 2500), "U_PWR1.5", "GND"),
        make_pin("plc_host_r2", "J101", "7", "GND", gnd("GND_SYS", 1500), "U_MCU1.12", "GND"),
        make_pin("plc_host_r2", "J101", "8", "SPI1_SCK", spi("SPI1", "sclk_out"), "U_MCU1.30", "PA5_SCK", series_components=("R101(33R)",)),
        make_pin("plc_host_r2", "J101", "9", "SPI1_MOSI", spi("SPI1", "mosi_out"), "U_MCU1.31", "PA7_MOSI", series_components=("R102(33R)",)),
        make_pin("plc_host_r2", "J101", "10", "SPI1_MISO", spi("SPI1", "miso_in"), "U_MCU1.32", "PA6_MISO", series_components=("R103(33R)",)),
        make_pin("plc_host_r2", "J101", "11", "SPI1_CS_N", spi("SPI1", "cs_out"), "U_MCU1.33", "PA4_CS", series_components=("R104(33R)",)),
        make_pin("plc_host_r2", "J101", "12", "UART0_TX", uart("UART0", "tx"), "U_MCU1.42", "PA9_TX"),
        make_pin("plc_host_r2", "J101", "13", "UART0_RX", uart("UART0", "rx"), "U_MCU1.43", "PA10_RX"),
        make_pin("plc_host_r2", "J101", "14", "CAN0_H", can("CAN0", "can_h"), "U_CAN1.7", "CANH", series_components=("L101(CMC)",)),
        make_pin("plc_host_r2", "J101", "15", "CAN0_L", can("CAN0", "can_l"), "U_CAN1.6", "CANL", series_components=("L101(CMC)",)),
        make_pin("plc_host_r2", "J101", "16", "NC_16", nc(), "NC", "NC"),
    )

    def _daughter_pins(bid: str, *, swap_io: bool = False, legacy_hv_shift: bool = False) -> tuple[BoardPinV2, ...]:
        if legacy_hv_shift:
            # Historical revision where pin 1 is 3.3V and pin 4 is 24V (S0 burn if mis-mated!)
            p1 = make_pin(bid, "J101", "1", "V3V3_IO", pwr("PWR_3V3", 3300, "sink", 500, "PWR_3V3"), "U_MCU2.1", "VDD_3V3")
            p2 = make_pin(bid, "J101", "2", "GND", gnd("GND_SYS", 2500), "U_MCU2.2", "GND")
            p3 = make_pin(bid, "J101", "3", "V5_BUS", pwr("PWR_5V", 5000, "sink", 1500, "PWR_5V"), "U_CAN2.3", "VCC_5V")
            p4 = make_pin(bid, "J101", "4", "V24_IN", pwr("PWR_24V", 24000, "sink", 2500, "PWR_24V"), "U_DC2.1", "VIN_24V")
        else:
            p1 = make_pin(bid, "J101", "1", "V24_A", pwr("PWR_24V", 24000, "sink", 2500, "PWR_24V"), "U_DC2.1", "VIN_24V_A")
            p2 = make_pin(bid, "J101", "2", "V24_B", pwr("PWR_24V", 24000, "sink", 2500, "PWR_24V"), "U_DC2.2", "VIN_24V_B")
            p3 = make_pin(bid, "J101", "3", "V5_BUS", pwr("PWR_5V", 5000, "sink", 1500, "PWR_5V"), "U_CAN2.3", "VCC_5V")
            p4 = make_pin(bid, "J101", "4", "V3V3_IO", pwr("PWR_3V3", 3300, "sink", 500, "PWR_3V3"), "U_MCU2.1", "VDD_3V3")
        p9 = make_pin(bid, "J101", "9", "SPI1_MISO" if swap_io else "SPI1_MOSI", spi("SPI1", "miso_out" if swap_io else "mosi_in"), "U_MCU2.20", "MISO" if swap_io else "MOSI")
        p10 = make_pin(bid, "J101", "10", "SPI1_MOSI" if swap_io else "SPI1_MISO", spi("SPI1", "mosi_in" if swap_io else "miso_out"), "U_MCU2.21", "MOSI" if swap_io else "MISO")
        p12 = make_pin(bid, "J101", "12", "UART0_TX" if swap_io else "UART0_RX", uart("UART0", "tx" if swap_io else "rx"), "U_MCU2.42", "TX" if swap_io else "RX")
        p13 = make_pin(bid, "J101", "13", "UART0_RX" if swap_io else "UART0_TX", uart("UART0", "rx" if swap_io else "tx"), "U_MCU2.43", "RX" if swap_io else "TX")
        p14 = make_pin(bid, "J101", "14", "CAN0_L" if swap_io else "CAN0_H", can("CAN0", "can_l" if swap_io else "can_h"), "U_CAN2.6", "CANL" if swap_io else "CANH")
        p15 = make_pin(bid, "J101", "15", "CAN0_H" if swap_io else "CAN0_L", can("CAN0", "can_h" if swap_io else "can_l"), "U_CAN2.7", "CANH" if swap_io else "CANL")
        return (
            p1, p2, p3, p4,
            make_pin(bid, "J101", "5", "GND", gnd("GND_SYS", 2500), "U_DC2.4", "GND"),
            make_pin(bid, "J101", "6", "GND", gnd("GND_SYS", 2500), "U_DC2.5", "GND"),
            make_pin(bid, "J101", "7", "GND", gnd("GND_SYS", 1500), "U_MCU2.12", "GND"),
            make_pin(bid, "J101", "8", "SPI1_SCK", spi("SPI1", "sclk_in"), "U_MCU2.19", "SCK"),
            p9, p10,
            make_pin(bid, "J101", "11", "SPI1_CS_N", spi("SPI1", "cs_in"), "U_MCU2.22", "CS_N"),
            p12, p13, p14, p15,
            make_pin(bid, "J101", "16", "NC_16", nc(), "NC", "NC"),
        )

    b_host = make_board("plc_host_r2", "plc_host", "r2", "host", "J101", hdr.part_number, hdr.footprint_aliases[0], host_pins)
    b_v1 = make_board("io_module_v1", "io_module", "v1", "daughter", "J101", hdr.part_number, hdr.footprint_aliases[0], _daughter_pins("io_module_v1", swap_io=False))
    b_v2 = make_board("io_module_v2", "io_module", "v2", "daughter", "J101", hdr.part_number, hdr.footprint_aliases[0], _daughter_pins("io_module_v2", swap_io=True))
    b_leg = make_board("io_module_legacy_s0", "io_module", "legacy", "daughter", "J101", hdr.part_number, hdr.footprint_aliases[0], _daughter_pins("io_module_legacy_s0", legacy_hv_shift=True))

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
        source="cases/benchmarks/industrial_16pin.py#industrial_16pin_mixed",
    )
    return workspace, order
