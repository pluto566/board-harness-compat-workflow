"""Synthetic benchmark scenario 4: 40-pin 2x20 IDC high-density industrial backplane."""

from __future__ import annotations

from harness.contracts import (
    ConductorV2,
    CostModel,
    ElectricalAttr,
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
    i2c,
    make_board,
    make_pin,
    make_rect_connector_pair,
    nc,
    pwr,
    shield,
    spi,
    uart,
)


def high_density_40pin_benchmark() -> tuple[WorkspaceEvidenceV2, WorkOrderV2]:
    """40-pin 2x20 IDC backplane stress benchmark with upper/lower bus rows, empty locks & partial population."""
    hdr40, hsg40 = make_rect_connector_pair(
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
        ("1", "V12_A", pwr("PWR_12V", 12000, "source", 2000, "PWR_12V"), "U_BP.1", "12V_A"),
        ("2", "V12_B", pwr("PWR_12V", 12000, "source", 2000, "PWR_12V"), "U_BP.2", "12V_B"),
        ("3", "V12_C", pwr("PWR_12V", 12000, "source", 2000, "PWR_12V"), "U_BP.3", "12V_C"),
        ("4", "V12_D", pwr("PWR_12V", 12000, "source", 2000, "PWR_12V"), "U_BP.4", "12V_D"),
        # 5..8: 4x 5V PWR
        ("5", "V5_A", pwr("PWR_5V", 5000, "source", 1500, "PWR_5V"), "U_BP.5", "5V_A"),
        ("6", "V5_B", pwr("PWR_5V", 5000, "source", 1500, "PWR_5V"), "U_BP.6", "5V_B"),
        ("7", "V5_C", pwr("PWR_5V", 5000, "source", 1500, "PWR_5V"), "U_BP.7", "5V_C"),
        ("8", "V5_D", pwr("PWR_5V", 5000, "source", 1500, "PWR_5V"), "U_BP.8", "5V_D"),
        # 9..10: 2x 3.3V PWR
        ("9", "V3V3_A", pwr("PWR_3V3", 3300, "source", 800, "PWR_3V3"), "U_BP.9", "3V3_A"),
        ("10", "V3V3_B", pwr("PWR_3V3", 3300, "source", 800, "PWR_3V3"), "U_BP.10", "3V3_B"),
        # 11..18: 8x GND return pins
        ("11", "GND", gnd("GND_SYS", 2000), "U_BP.11", "GND1"),
        ("12", "GND", gnd("GND_SYS", 2000), "U_BP.12", "GND2"),
        ("13", "GND", gnd("GND_SYS", 2000), "U_BP.13", "GND3"),
        ("14", "GND", gnd("GND_SYS", 2000), "U_BP.14", "GND4"),
        ("15", "GND", gnd("GND_SYS", 1500), "U_BP.15", "GND5"),
        ("16", "GND", gnd("GND_SYS", 1500), "U_BP.16", "GND6"),
        ("17", "GND", gnd("GND_SYS", 1500), "U_BP.17", "GND7"),
        ("18", "GND", gnd("GND_SYS", 1500), "U_BP.18", "GND8"),
        # 19..22: SPI0
        ("19", "SPI0_SCK", spi("SPI0", "sclk_out"), "U_SOC.A1", "SPI0_SCK"),
        ("20", "SPI0_MOSI", spi("SPI0", "mosi_out"), "U_SOC.A2", "SPI0_MOSI"),
        ("21", "SPI0_MISO", spi("SPI0", "miso_in"), "U_SOC.A3", "SPI0_MISO"),
        ("22", "SPI0_CS_N", spi("SPI0", "cs_out"), "U_SOC.A4", "SPI0_CS_N"),
        # 23..26: SPI1
        ("23", "SPI1_SCK", spi("SPI1", "sclk_out"), "U_SOC.B1", "SPI1_SCK"),
        ("24", "SPI1_MOSI", spi("SPI1", "mosi_out"), "U_SOC.B2", "SPI1_MOSI"),
        ("25", "SPI1_MISO", spi("SPI1", "miso_in"), "U_SOC.B3", "SPI1_MISO"),
        ("26", "SPI1_CS_N", spi("SPI1", "cs_out"), "U_SOC.B4", "SPI1_CS_N"),
        # 27..30: UART0 & UART1
        ("27", "UART0_TX", uart("UART0", "tx"), "U_SOC.C1", "U0_TX"),
        ("28", "UART0_RX", uart("UART0", "rx"), "U_SOC.C2", "U0_RX"),
        ("29", "UART1_TX", uart("UART1", "tx"), "U_SOC.C3", "U1_TX"),
        ("30", "UART1_RX", uart("UART1", "rx"), "U_SOC.C4", "U1_RX"),
        # 31..34: I2C0 & I2C1
        ("31", "I2C0_SCL", i2c("I2C0", "scl"), "U_SOC.D1", "I2C0_SCL"),
        ("32", "I2C0_SDA", i2c("I2C0", "sda"), "U_SOC.D2", "I2C0_SDA"),
        ("33", "I2C1_SCL", i2c("I2C1", "scl"), "U_SOC.D3", "I2C1_SCL"),
        ("34", "I2C1_SDA", i2c("I2C1", "sda"), "U_SOC.D4", "I2C1_SDA"),
        # 35..36: CAN0 diff pair
        ("35", "CAN0_H", can("CAN0", "can_h"), "U_CAN.7", "CANH"),
        ("36", "CAN0_L", can("CAN0", "can_l"), "U_CAN.6", "CANL"),
        # 37: SHIELD
        ("37", "CHASSIS_SHIELD", shield(), "SH1.1", "SHIELD"),
        # 38..40: NC empty cavities (39, 40 locked empty)
        ("38", "NC_38", nc(), "NC", "NC"),
        ("39", "NC_39", nc(), "NC", "NC"),
        ("40", "NC_40", nc(), "NC", "NC"),
    ]

    def _complement(e: ElectricalAttr) -> ElectricalAttr:
        if e.protocol == "PWR":
            return pwr(e.bus_group, e.voltage_nom_mv or 3300, "sink", e.current_ma or 500, e.signal_name)
        if e.protocol == "UART":
            return uart(e.bus_group, "rx" if e.role == "tx" else "tx", e.voltage_nom_mv or 3300)
        if e.protocol == "SPI":
            swap = {"sclk_out": "sclk_in", "mosi_out": "mosi_in", "miso_in": "miso_out", "cs_out": "cs_in"}
            return spi(e.bus_group, swap[e.role], e.voltage_nom_mv or 3300)
        return e

    host_pins = tuple(make_pin("backplane_host_r3", "J200", c, n, e, dp, pn) for c, n, e, dp, pn in host_defs)
    v1_pins = tuple(
        make_pin("compute_blade_v1", "J200", c, n, _complement(e), dp.replace("U_BP", "U_BL").replace("U_SOC", "U_CPU"), pn)
        for c, n, e, dp, pn in host_defs
    )

    # compute_blade_v2: 3-cycle permutation on SPI1 (23->24->25->23) + 2-cycle on UART1 (29<->30)
    v2_remap = {"23": "24", "24": "25", "25": "23", "29": "30", "30": "29"}
    v2_defs_by_cav: dict[str, tuple[str, ElectricalAttr, str, str]] = {}
    for c, n, e, dp, pn in host_defs:
        target_c = v2_remap.get(c, c)
        v2_defs_by_cav[target_c] = (n, _complement(e), dp.replace("U_BP", "U_BL").replace("U_SOC", "U_CPU"), pn)
    v2_pins = tuple(
        make_pin("compute_blade_v2", "J200", str(i), *v2_defs_by_cav[str(i)])
        for i in range(1, 41)
    )

    b_host = make_board("backplane_host_r3", "backplane", "r3", "host", "J200", hdr40.part_number, hdr40.footprint_aliases[0], host_pins)
    b_v1 = make_board("compute_blade_v1", "compute_blade", "v1", "daughter", "J200", hdr40.part_number, hdr40.footprint_aliases[0], v1_pins)
    b_v2 = make_board("compute_blade_v2", "compute_blade", "v2", "daughter", "J200", hdr40.part_number, hdr40.footprint_aliases[0], v2_pins)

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
        source="cases/benchmarks/high_density_40pin.py#high_density_40pin_benchmark",
    )
    return workspace, order
