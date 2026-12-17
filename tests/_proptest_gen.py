"""Shrinkable domain generators and workspace builders for historical-bug property tests."""

from __future__ import annotations

from collections.abc import Sequence

from harness.contracts import (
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
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from tests._fuzz_helpers import attr_gnd, attr_i2c, attr_nc, attr_pwr, attr_uart, make_board, make_board_conn, make_spec, make_ws
from tests._proptest import Strategy, booleans, builds, integers, lists, none_or, permutations, sampled_from, tuples


def make_rated_pair_specs(
    series: str,
    circuits: int,
    *,
    rated_ma: int | None = 5000,
    rated_mv: int | None = 250000,
    min_awg: int = 16,
    max_awg: int = 30,
    max_crimps: int = 1,
    mech_pads: Sequence[str] = (),
) -> tuple[ConnectorSpec, ConnectorSpec]:
    """Create a mated header + housing pair with optional unrated or mechanical cavities."""
    hdr_pn, hsg_pn = f"{series}-H{circuits}", f"{series}-S{circuits}"
    cavs = [
        CavitySpec(str(i), str(i), 1, i, (i - 1) * 2500, 0, rated_ma, min_awg, max_awg, max_crimps)
        for i in range(1, circuits + 1)
    ]
    for idx, mp in enumerate(mech_pads, start=1):
        cavs.append(CavitySpec(mp, mp, 1, circuits + idx, (circuits + idx) * 2500, 0, None, 0, 0, 0, True))
    key = KeyingSpec(f"{series}-{circuits}", "slot_top", mating_series=(series,))
    hdr = ConnectorSpec(
        hdr_pn, "PropMfg", series, "header", "tht_vertical", 2500, 1, circuits, tuple(cavs),
        key, (hsg_pn,), rated_voltage_mv=rated_mv, rated_current_ma=rated_ma,
    )
    hsg = ConnectorSpec(
        hsg_pn, "PropMfg", series, "housing", "cable_free", 2500, 1, circuits, tuple(cavs[:circuits]),
        key, (hdr_pn,), rated_voltage_mv=rated_mv, rated_current_ma=rated_ma,
    )
    return hdr, hsg


def make_p2p_harness(
    harness_id: str,
    housing_part: str,
    mapping: Sequence[tuple[str, str]],
    *,
    host_end: str = "A",
    target_end: str = "B",
    circuits: int = 0,
    awg: int = 22,
    rated_ma: int | None = 3000,
    weights: Sequence[int] | None = None,
    awgs: Sequence[int] | None = None,
    rated_mas: Sequence[int | None] | None = None,
    spare_host_cavs: Sequence[str] = (),
    spare_target_cavs: Sequence[str] = (),
) -> HarnessTopologyV2:
    """Build a 2-end harness with optional heterogeneous wire properties and floating spares."""
    c_cnt = circuits or max(
        [int(c) for pair in mapping for c in pair if c.isdigit()] + [1]
    )
    ends = (
        HarnessEndV2(host_end, housing_part, circuits=c_cnt),
        HarnessEndV2(target_end, housing_part, circuits=c_cnt),
    )
    conds: list[ConductorV2] = []
    for idx, (ca, cb) in enumerate(mapping, start=1):
        w = weights[idx - 1] if weights and idx - 1 < len(weights) else 100
        a = awgs[idx - 1] if awgs and idx - 1 < len(awgs) else awg
        r = rated_mas[idx - 1] if rated_mas and idx - 1 < len(rated_mas) else rated_ma
        conds.append(
            ConductorV2(
                f"W{idx}",
                (TerminalRef(host_end, ca), TerminalRef(target_end, cb)),
                awg=a,
                rated_current_ma=r,
                repin_cost_weight=w,
            )
        )
    s_idx = len(conds) + 1
    for ca in spare_host_cavs:
        conds.append(ConductorV2(f"W{s_idx}", (TerminalRef(host_end, ca),), awg=awg, rated_current_ma=rated_ma))
        s_idx += 1
    for cb in spare_target_cavs:
        conds.append(ConductorV2(f"W{s_idx}", (TerminalRef(target_end, cb),), awg=awg, rated_current_ma=rated_ma))
        s_idx += 1
    return HarnessTopologyV2(harness_id, ends, tuple(conds), source="proptest")


def make_y_harness(
    harness_id: str,
    housing_part: str,
    branch_triples: Sequence[tuple[str, str, str]],
    *,
    host_end: str = "A",
    b1_end: str = "B1",
    b2_end: str = "B2",
    circuits: int = 4,
    host_pos: int = 0,
    rated_ma: int | None = 3000,
    awg: int = 22,
    extra_p2p: Sequence[tuple[str, str, str]] = (),
) -> HarnessTopologyV2:
    """Build a 3-end Y-branch harness with configurable host terminal position in `cond.terminals`."""
    ends = (
        HarnessEndV2(host_end, housing_part, circuits=circuits),
        HarnessEndV2(b1_end, housing_part, circuits=circuits),
        HarnessEndV2(b2_end, housing_part, circuits=circuits),
    )
    conds: list[ConductorV2] = []
    for idx, (ca, cb1, cb2) in enumerate(branch_triples, start=1):
        terms = [TerminalRef(host_end, ca), TerminalRef(b1_end, cb1), TerminalRef(b2_end, cb2)]
        pos = host_pos % 3
        if pos == 1:
            terms = [terms[1], terms[0], terms[2]]
        elif pos == 2:
            terms = [terms[1], terms[2], terms[0]]
        conds.append(ConductorV2(f"W{idx}", tuple(terms), awg=awg, rated_current_ma=rated_ma))
    for offset, (ca, end_id, cb) in enumerate(extra_p2p, start=len(conds) + 1):
        t_pair = (TerminalRef(host_end, ca), TerminalRef(end_id, cb))
        if host_pos % 2 == 1:
            t_pair = (t_pair[1], t_pair[0])
        conds.append(ConductorV2(f"W{offset}", t_pair, awg=awg, rated_current_ma=rated_ma))
    return HarnessTopologyV2(harness_id, ends, tuple(conds), source="proptest")


def make_standard_4pin_boards(
    host_perm: Sequence[int] = (1, 2, 3, 4),
    sub_perm: Sequence[int] = (1, 2, 3, 4),
    *,
    hdr_part: str = "P4-H4",
    host_id: str = "MAIN",
    sub_id: str = "SUB",
    pwr_mv: int = 5000,
    pwr_src_ma: int = 2000,
    pwr_snk_ma: int = 500,
    uart_mv: int = 3300,
    host_ref: str = "J1",
    sub_ref: str = "J1",
) -> tuple[BoardArtifactV2, BoardArtifactV2]:
    """Create a standard 4-pin PWR+GND+UART_TX+UART_RX host/sub board pair with custom pin permutations."""
    h_defs = [
        ("V5", attr_pwr("source", pwr_mv, pwr_src_ma)),
        ("GND", attr_gnd()),
        ("TX", attr_uart("tx", "U0", uart_mv)),
        ("RX", attr_uart("rx", "U0", uart_mv)),
    ]
    s_defs = [
        ("V5", attr_pwr("sink", pwr_mv, pwr_snk_ma)),
        ("GND", attr_gnd()),
        ("RX", attr_uart("rx", "U0", uart_mv)),
        ("TX", attr_uart("tx", "U0", uart_mv)),
    ]
    h_pins = [(str(host_perm[i]), h_defs[i][0], h_defs[i][1]) for i in range(4)]
    s_pins = [(str(sub_perm[i]), s_defs[i][0], s_defs[i][1]) for i in range(4)]
    return (
        make_board(host_id, "host", [make_board_conn(host_id, host_ref, hdr_part, h_pins)]),
        make_board(sub_id, "target", [make_board_conn(sub_id, sub_ref, hdr_part, s_pins)]),
    )


def make_i2c_4pin_boards(
    host_perm: Sequence[int] = (1, 2, 3, 4),
    sub_perm: Sequence[int] = (1, 2, 3, 4),
    *,
    hdr_part: str = "P4-H4",
    host_id: str = "MAIN",
    sub_id: str = "SUB",
    pwr_mv: int = 5000,
    pwr_src_ma: int = 2000,
    pwr_snk_ma: int = 400,
) -> tuple[BoardArtifactV2, BoardArtifactV2]:
    """Create a 4-pin PWR+GND+I2C_SDA+I2C_SCL host/sub board pair (Y-branch compatible)."""
    h_defs = [
        ("V5", attr_pwr("source", pwr_mv, pwr_src_ma)),
        ("GND", attr_gnd()),
        ("SDA", attr_i2c("sda", "I2C0")),
        ("SCL", attr_i2c("scl", "I2C0")),
    ]
    s_defs = [
        ("V5", attr_pwr("sink", pwr_mv, pwr_snk_ma)),
        ("GND", attr_gnd()),
        ("SDA", attr_i2c("sda", "I2C0")),
        ("SCL", attr_i2c("scl", "I2C0")),
    ]
    h_pins = [(str(host_perm[i]), h_defs[i][0], h_defs[i][1]) for i in range(4)]
    s_pins = [(str(sub_perm[i]), s_defs[i][0], s_defs[i][1]) for i in range(4)]
    return (
        make_board(host_id, "host", [make_board_conn(host_id, "J1", hdr_part, h_pins)]),
        make_board(sub_id, "target", [make_board_conn(sub_id, "J1", hdr_part, s_pins)]),
    )


def perm4_strategy() -> Strategy[tuple[int, ...]]:
    return permutations((1, 2, 3, 4))


def perm5_strategy() -> Strategy[tuple[int, ...]]:
    return permutations((1, 2, 3, 4, 5))


def voltage_mv_strategy() -> Strategy[int | None]:
    return none_or(
        integers(-48000, 48000, edge_cases=(-24000, -12000, -5000, -3300, -1, 0, 1, 1800, 3300, 3600, 5000, 5500, 12000, 24000)),
        p_none=0.15,
    )


def custom_end_id_strategy() -> Strategy[str]:
    return sampled_from(("A", "B", "P1", "P2", "J_MCU", "J_SENS", "E_HOST", "E_DRV", "LEFT", "RIGHT"))


def permission_flags_strategy() -> Strategy[dict[str, bool]]:
    """Generate arbitrary subsets of additional permission flags beyond basic repin."""
    return builds(
        lambda add_w, park_w, rehouse, adapter, fix_prot: {
            "allow_add_wire": add_w,
            "allow_park_wire": park_w,
            "allow_rehouse": rehouse,
            "allow_adapter": adapter,
            "allow_fix_miswired_protected": fix_prot,
        },
        booleans(),
        booleans(),
        booleans(),
        booleans(),
        booleans(),
    )


def sop_graph_strategy() -> Strategy[tuple[int, list[tuple[str, str, str]], list[tuple[str, str]], list[tuple[str, str]], list[tuple[str, str]]]]:
    """Generate random multi-crimp/rho/cycle move graphs on 3..8 cavities with parks, removes, and adds.

    Returns `(circuits, moves_from_to, staying_wires, park_or_remove_wires, add_wires)` where
    `moves_from_to` is `[(wire_id, src_cav, dst_cav), ...]`, `staying_wires` is `[(wire_id, cav), ...]`,
    `park_or_remove_wires` is `[(wire_id, cav), ...]`, and `add_wires` is `[(wire_id, dst_cav), ...]`.
    """

    def _build(
        circuits: int,
        n_move: int,
        raw_src: list[int],
        raw_dst: list[int],
        n_stay: int,
        raw_stay: list[int],
        n_park: int,
        raw_park: list[int],
        n_add: int,
        raw_add: list[int],
    ) -> tuple[int, list[tuple[str, str, str]], list[tuple[str, str]], list[tuple[str, str]], list[tuple[str, str]]]:
        moves: list[tuple[str, str, str]] = []
        w_no = 1
        for i in range(min(n_move, len(raw_src), len(raw_dst))):
            s = (raw_src[i] % circuits) + 1
            d = (raw_dst[i] % circuits) + 1
            if s == d:
                d = (s % circuits) + 1
            moves.append((f"W{w_no}", str(s), str(d)))
            w_no += 1
        staying: list[tuple[str, str]] = []
        for i in range(min(n_stay, len(raw_stay))):
            c = (raw_stay[i] % circuits) + 1
            staying.append((f"W{w_no}", str(c)))
            w_no += 1
        parked: list[tuple[str, str]] = []
        for i in range(min(n_park, len(raw_park))):
            c = (raw_park[i] % circuits) + 1
            parked.append((f"W{w_no}", str(c)))
            w_no += 1
        added: list[tuple[str, str]] = []
        for i in range(min(n_add, len(raw_add))):
            c = (raw_add[i] % circuits) + 1
            added.append((f"W_ADD_{i + 1}", str(c)))
        return circuits, moves, staying, parked, added

    idx_list = lists(integers(0, 15), min_size=1, max_size=9)
    return builds(
        _build,
        integers(3, 8),
        integers(1, 7),
        idx_list,
        idx_list,
        integers(0, 2),
        lists(integers(0, 15), min_size=0, max_size=3),
        integers(0, 2),
        lists(integers(0, 15), min_size=0, max_size=3),
        integers(0, 2),
        lists(integers(0, 15), min_size=0, max_size=3),
    )


__all__ = [
    "CostModel",
    "LockConstraint",
    "TargetSpec",
    "WorkOrderV2",
    "WorkspaceEvidenceV2",
    "attr_gnd",
    "attr_i2c",
    "attr_nc",
    "attr_pwr",
    "attr_uart",
    "custom_end_id_strategy",
    "make_board",
    "make_board_conn",
    "make_i2c_4pin_boards",
    "make_p2p_harness",
    "make_rated_pair_specs",
    "make_spec",
    "make_standard_4pin_boards",
    "make_ws",
    "make_y_harness",
    "perm4_strategy",
    "perm5_strategy",
    "permission_flags_strategy",
    "sop_graph_strategy",
    "voltage_mv_strategy",
]
