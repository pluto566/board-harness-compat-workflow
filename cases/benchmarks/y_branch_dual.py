"""Synthetic benchmark scenario 2: one-to-two Y-branch dual-daughter harness."""

from __future__ import annotations

from harness.contracts import (
    ConductorV2,
    CostModel,
    HarnessEndV2,
    HarnessTopologyV2,
    TargetSpec,
    TerminalRef,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from harness.io_utils import manifest_id

from .builders import SYNTHETIC_TIER, gnd, make_board, make_pin, make_rect_connector_pair, pwr, uart


def y_branch_dual_daughter() -> tuple[WorkspaceEvidenceV2, WorkOrderV2]:
    """One-to-two Y-branch harness: host 6-pin splits shared PWR+GND and 2 UARTs to 2 daughters."""
    hdr6, hsg6 = make_rect_connector_pair(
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
    hdr4, hsg4 = make_rect_connector_pair(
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

    b_host = make_board(
        "gateway_main",
        "gateway",
        "r1",
        "host",
        "J1",
        hdr6.part_number,
        hdr6.footprint_aliases[0],
        (
            make_pin("gateway_main", "J1", "1", "V5_BUS", pwr("PWR_5V", 5000, "source", 2000, "PWR_5V"), "U1.1", "5V_OUT"),
            make_pin("gateway_main", "J1", "2", "GND", gnd("GND_SYS", 2000), "U1.2", "GND"),
            make_pin("gateway_main", "J1", "3", "UART1_TX", uart("UART1", "tx"), "U1.10", "U1_TX"),
            make_pin("gateway_main", "J1", "4", "UART1_RX", uart("UART1", "rx"), "U1.11", "U1_RX"),
            make_pin("gateway_main", "J1", "5", "UART2_TX", uart("UART2", "tx"), "U1.14", "U2_TX"),
            make_pin("gateway_main", "J1", "6", "UART2_RX", uart("UART2", "rx"), "U1.15", "U2_RX"),
        ),
    )
    b_d1 = make_board(
        "sensor_node_a",
        "sensor_node",
        "v1",
        "daughter",
        "J1",
        hdr4.part_number,
        hdr4.footprint_aliases[0],
        (
            make_pin("sensor_node_a", "J1", "1", "V5_BUS", pwr("PWR_5V", 5000, "sink", 800, "PWR_5V"), "U2.1", "VIN_5V"),
            make_pin("sensor_node_a", "J1", "2", "GND", gnd("GND_SYS", 800), "U2.2", "GND"),
            make_pin("sensor_node_a", "J1", "3", "UART1_RX", uart("UART1", "rx"), "U2.5", "RXD"),
            make_pin("sensor_node_a", "J1", "4", "UART1_TX", uart("UART1", "tx"), "U2.6", "TXD"),
        ),
    )
    b_d2 = make_board(
        "actuator_node_b",
        "actuator_node",
        "v2",
        "daughter",
        "J1",
        hdr4.part_number,
        hdr4.footprint_aliases[0],
        (
            make_pin("actuator_node_b", "J1", "1", "V5_BUS", pwr("PWR_5V", 5000, "sink", 900, "PWR_5V"), "U3.1", "VIN_5V"),
            make_pin("actuator_node_b", "J1", "2", "GND", gnd("GND_SYS", 900), "U3.2", "GND"),
            make_pin("actuator_node_b", "J1", "3", "UART2_RX", uart("UART2", "rx"), "U3.5", "RXD"),
            make_pin("actuator_node_b", "J1", "4", "UART2_TX", uart("UART2", "tx"), "U3.6", "TXD"),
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
        source="cases/benchmarks/y_branch_dual.py#y_branch_dual_daughter",
    )
    return workspace, order
