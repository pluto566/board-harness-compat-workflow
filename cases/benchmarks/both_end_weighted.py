"""Synthetic benchmark scenario 3: both-end weighted repin with multi-stock selection."""

from __future__ import annotations

from harness.contracts import (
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

from .builders import SYNTHETIC_TIER, gnd, make_board, make_pin, make_rect_connector_pair, pwr, spi, uart


def both_end_weighted_repin() -> tuple[WorkspaceEvidenceV2, WorkOrderV2]:
    """Both ends movable with A-end cost 300 vs B-end cost 100 and 3 candidate stock harnesses."""
    hdr8, hsg8 = make_rect_connector_pair(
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

    b_host = make_board(
        "ctrl_host",
        "ctrl_host",
        "r1",
        "host",
        "J1",
        hdr8.part_number,
        hdr8.footprint_aliases[0],
        (
            make_pin("ctrl_host", "J1", "1", "V5_BUS", pwr("PWR_5V", 5000, "source", 1200, "PWR_5V"), "U1.1", "5V"),
            make_pin("ctrl_host", "J1", "2", "GND", gnd("GND_SYS", 1200), "U1.2", "GND"),
            make_pin("ctrl_host", "J1", "3", "UART0_TX", uart("UART0", "tx"), "U1.3", "TX"),
            make_pin("ctrl_host", "J1", "4", "UART0_RX", uart("UART0", "rx"), "U1.4", "RX"),
            make_pin("ctrl_host", "J1", "5", "SPI0_SCK", spi("SPI0", "sclk_out"), "U1.5", "SCK"),
            make_pin("ctrl_host", "J1", "6", "SPI0_MOSI", spi("SPI0", "mosi_out"), "U1.6", "MOSI"),
            make_pin("ctrl_host", "J1", "7", "SPI0_MISO", spi("SPI0", "miso_in"), "U1.7", "MISO"),
            make_pin("ctrl_host", "J1", "8", "SPI0_CS_N", spi("SPI0", "cs_out"), "U1.8", "CS_N"),
        ),
    )
    b_target = make_board(
        "servo_drive_v2",
        "servo_drive",
        "v2",
        "daughter",
        "J1",
        hdr8.part_number,
        hdr8.footprint_aliases[0],
        (
            make_pin("servo_drive_v2", "J1", "1", "V5_BUS", pwr("PWR_5V", 5000, "sink", 1200, "PWR_5V"), "U2.1", "5V"),
            make_pin("servo_drive_v2", "J1", "2", "GND", gnd("GND_SYS", 1200), "U2.2", "GND"),
            make_pin("servo_drive_v2", "J1", "3", "UART0_RX", uart("UART0", "rx"), "U2.3", "RX"),
            make_pin("servo_drive_v2", "J1", "4", "UART0_TX", uart("UART0", "tx"), "U2.4", "TX"),
            make_pin("servo_drive_v2", "J1", "5", "SPI0_SCK", spi("SPI0", "sclk_in"), "U2.5", "SCK"),
            make_pin("servo_drive_v2", "J1", "6", "SPI0_MOSI", spi("SPI0", "mosi_in"), "U2.6", "MOSI"),
            make_pin("servo_drive_v2", "J1", "7", "SPI0_MISO", spi("SPI0", "miso_out"), "U2.7", "MISO"),
            make_pin("servo_drive_v2", "J1", "8", "SPI0_CS_N", spi("SPI0", "cs_in"), "U2.8", "CS_N"),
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
        source="cases/benchmarks/both_end_weighted.py#both_end_weighted_repin",
    )
    return workspace, order
