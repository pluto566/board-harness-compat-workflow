"""Synthetic benchmark scenario 5: 2x6x5 fleet compatibility matrix & minimal SKU set cover."""

from __future__ import annotations

from harness.contracts import (
    BoardArtifactV2,
    BoardPinV2,
    ConductorV2,
    CostModel,
    ElectricalAttr,
    HarnessEndV2,
    HarnessTopologyV2,
    TargetSpec,
    TerminalRef,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from harness.io_utils import manifest_id

from .builders import SYNTHETIC_TIER, gnd, i2c, make_board, make_pin, make_rect_connector_pair, pwr, uart


def fleet_set_cover_matrix() -> tuple[WorkspaceEvidenceV2, WorkOrderV2]:
    """2 hosts x 6 daughter revisions x 5 stock harnesses with S0 mis-mating & minimal SKU Set Cover."""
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

    def _host_pins(bid: str, v_mv: int) -> tuple[BoardPinV2, ...]:
        return (
            make_pin(bid, "J1", "1", f"PWR_{v_mv}MV", pwr(f"PWR_{v_mv}MV", v_mv, "source", 1500, "PWR"), "U1.1", "PWR"),
            make_pin(bid, "J1", "2", "GND", gnd("GND_SYS", 1500), "U1.2", "GND"),
            make_pin(bid, "J1", "3", "UART_TX", uart("UART0", "tx"), "U1.3", "TX"),
            make_pin(bid, "J1", "4", "UART_RX", uart("UART0", "rx"), "U1.4", "RX"),
            make_pin(bid, "J1", "5", "I2C_SCL", i2c("I2C0", "scl"), "U1.5", "SCL"),
            make_pin(bid, "J1", "6", "I2C_SDA", i2c("I2C0", "sda"), "U1.6", "SDA"),
        )

    b_h1 = make_board("host_gen1", "host_fleet", "gen1", "host", "J1", hdr6.part_number, hdr6.footprint_aliases[0], _host_pins("host_gen1", 5000))
    b_h2 = make_board("host_gen2", "host_fleet", "gen2", "host", "J1", hdr6.part_number, hdr6.footprint_aliases[0], _host_pins("host_gen2", 12000))

    # 6 daughter revisions:
    # r1, r2: 5V family (r1 straight, r2 I2C swapped -> both matched by HF_01/HF_04)
    # r3, r4: 5V UART swapped family (matched by HF_02)
    # r5, r6: 12V family with PWR/GND relocated to pins 6/5 (S0 burn if plugged with 5V straight harness!)
    def _sub_board(bid: str, rev: str, layout: list[tuple[str, str, ElectricalAttr]]) -> BoardArtifactV2:
        pins = tuple(make_pin(bid, "J1", c, net, attr, f"U2.{c}", net) for c, net, attr in layout)
        return make_board(bid, "sub_fleet", rev, "daughter", "J1", hdr6.part_number, hdr6.footprint_aliases[0], pins)

    b_r1 = _sub_board("sub_r1", "r1", [("1", "PWR_5000MV", pwr("PWR_5000MV", 5000, "sink", 800)), ("2", "GND", gnd()), ("3", "UART_RX", uart("UART0", "rx")), ("4", "UART_TX", uart("UART0", "tx")), ("5", "I2C_SCL", i2c("I2C0", "scl")), ("6", "I2C_SDA", i2c("I2C0", "sda"))])
    b_r2 = _sub_board("sub_r2", "r2", [("1", "PWR_5000MV", pwr("PWR_5000MV", 5000, "sink", 800)), ("2", "GND", gnd()), ("3", "UART_RX", uart("UART0", "rx")), ("4", "UART_TX", uart("UART0", "tx")), ("5", "I2C_SCL", i2c("I2C0", "scl")), ("6", "I2C_SDA", i2c("I2C0", "sda"))])
    b_r3 = _sub_board("sub_r3", "r3", [("1", "PWR_5000MV", pwr("PWR_5000MV", 5000, "sink", 800)), ("2", "GND", gnd()), ("3", "UART_TX", uart("UART0", "tx")), ("4", "UART_RX", uart("UART0", "rx")), ("5", "I2C_SCL", i2c("I2C0", "scl")), ("6", "I2C_SDA", i2c("I2C0", "sda"))])
    b_r4 = _sub_board("sub_r4", "r4", [("1", "PWR_5000MV", pwr("PWR_5000MV", 5000, "sink", 800)), ("2", "GND", gnd()), ("3", "UART_TX", uart("UART0", "tx")), ("4", "UART_RX", uart("UART0", "rx")), ("5", "I2C_SDA", i2c("I2C0", "sda")), ("6", "I2C_SCL", i2c("I2C0", "scl"))])
    b_r5 = _sub_board("sub_r5", "r5", [("1", "I2C_SCL", i2c("I2C0", "scl")), ("2", "I2C_SDA", i2c("I2C0", "sda")), ("3", "UART_RX", uart("UART0", "rx")), ("4", "UART_TX", uart("UART0", "tx")), ("5", "GND", gnd()), ("6", "PWR_12000MV", pwr("PWR_12000MV", 12000, "sink", 1000))])
    b_r6 = _sub_board("sub_r6", "r6", [("1", "I2C_SCL", i2c("I2C0", "scl")), ("2", "I2C_SDA", i2c("I2C0", "sda")), ("3", "UART_RX", uart("UART0", "rx")), ("4", "UART_TX", uart("UART0", "tx")), ("5", "GND", gnd()), ("6", "PWR_12000MV", pwr("PWR_12000MV", 12000, "sink", 1000))])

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
        source="cases/benchmarks/fleet_set_cover.py#fleet_set_cover_matrix",
    )
    return workspace, order
