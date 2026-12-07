"""Regression tests for solver/recheck consistency: P0-1, P0-3/new-P0, Y-branch product & L2 mixed gauge."""

from __future__ import annotations

import unittest
from collections.abc import Sequence
from dataclasses import replace

from harness.contracts import (
    ACTION_TIER_REUSE,
    BoardArtifactV2, BoardConnectorV2, BoardPinV2, CandidateWiringV2, CavitySpec, ConductorV2,
    ConnectorSpec, ElectricalAttr, HarnessEndV2, HarnessTopologyV2, KeyingSpec,
    SolveResultV2, SolveSolutionV2, TargetSpec, TerminalRef, WorkOrderV2, WorkspaceEvidenceV2,
)
from harness.recheck import RecheckErrorV2, recheck_v2
from harness.recheck.circuit import _rc_simulate_assembly
from harness.recheck.matrix_check import DEFAULT_MAX_Y_BRANCH_COMBOS
from harness.solver import evaluate_board_pair_hazard, solve_v2
from harness.solver.l2_flow import _solve_l2_dual_or_flow

_PROT = frozenset({"PWR", "GND"})


def _spec(
    part: str, series: str, gender: str, circuits: int, mating: str,
    *, rated_ma: int = 3000, min_awg: int = 18, max_awg: int = 30, max_crimps: int = 1,
    cav_overrides: dict[str, tuple[int, int, int, int]] | None = None,
) -> ConnectorSpec:
    cavs = []
    for i in range(1, circuits + 1):
        cid = str(i)
        c_ma, c_min, c_max, c_cr = (
            cav_overrides[cid] if cav_overrides and cid in cav_overrides else (rated_ma, min_awg, max_awg, max_crimps)
        )
        cavs.append(CavitySpec(cid, cid, 1, i, (i - 1) * 2500, 0, c_ma, c_min, c_max, c_cr))
    return ConnectorSpec(
        part, "Generic", series, gender, "tht_vertical" if gender == "header" else "cable_free",
        2500, 1, circuits, tuple(cavs), KeyingSpec(f"{series}-{circuits}", "slot_top", (series,)),
        (mating,), rated_current_ma=rated_ma,
    )


def _bc(bid: str, ref: str, part: str, pin_defs: Sequence[tuple[str, str, ElectricalAttr]]) -> BoardConnectorV2:
    pins = tuple(BoardPinV2(bid, ref, cav, cav, net, attr) for cav, net, attr in pin_defs)
    return BoardConnectorV2(bid, ref, part, part, pins)


def _board(bid: str, role: str, conns: Sequence[BoardConnectorV2]) -> BoardArtifactV2:
    return BoardArtifactV2(f"art-{bid}", bid, "test", "r1", role, "synthetic_test", "synthetic_benchmark", tuple(conns))


def _ws(snap: str, boards: Sequence[BoardArtifactV2], conns: Sequence[ConnectorSpec], inv: Sequence[HarnessTopologyV2]) -> WorkspaceEvidenceV2:
    return WorkspaceEvidenceV2(snap, "synth", tuple(boards), tuple(conns), tuple(inv), _PROT)


def _uart(role: str, *, bus: str = "UART0", max_tol: int = 3600) -> ElectricalAttr:
    return ElectricalAttr(
        bus, "UART", role, 3300, 0, 3300, max_tol, None, "ISO0",
        pull_type="push_pull" if role == "tx" else None, signal_name=role.upper(),
        direction="out" if role == "tx" else "in",
    )


def _pwr(role: str, mv: int, ma: int | None, *, bus: str = "PWR_5V") -> ElectricalAttr:
    return ElectricalAttr(bus, "PWR", role, mv, mv - 200, mv + 200, mv + 300, ma, "ISO0", signal_name="PWR")


def _gnd() -> ElectricalAttr:
    return ElectricalAttr("GND", "GND", "gnd", 0, 0, 0, 0, None, "ISO0", signal_name="GND")


def _nc() -> ElectricalAttr:
    return ElectricalAttr("NC", "NC", "nc", signal_name="NC")


def _h2(
    hid: str, hsg: str, key: str, circuits: int,
    wires: Sequence[tuple[str, str, str, int, int, bool]],
    *, e_a: str = "A", e_b: str = "B", ref_a: str = "J1", ref_b: str = "J1",
) -> HarnessTopologyV2:
    ends = (HarnessEndV2(e_a, hsg, key, "host", ref_a, circuits), HarnessEndV2(e_b, hsg, key, "target", ref_b, circuits))
    conds = tuple(
        ConductorV2(wid, (TerminalRef(e_a, ca, ref_a), TerminalRef(e_b, cb, ref_b, parked=pk)), awg=awg, rated_current_ma=ma)
        for wid, ca, cb, awg, ma, pk in wires
    )
    return HarnessTopologyV2(hid, ends, conds)


class MatrixAndMultiConnectorTests(unittest.TestCase):
    """Item 1 (P0-1): custom connector/end names (no J1/B hardcode) and same-board multi-connector matching."""

    def test_custom_end_and_connector_ref_matrix_recheck_pass_and_unsat(self) -> None:
        hdr, hsg = _spec("H4", "XH", "header", 4, "P4"), _spec("P4", "XH", "housing", 4, "H4")
        ps, pk, gnd, tx, rx = _pwr("source", 3300, 1000, bus="PWR_3V3"), _pwr("sink", 3300, 500, bus="PWR_3V3"), _gnd(), _uart("tx"), _uart("rx")

        host = _board("M_CUST", "host", [_bc("M_CUST", "P10", "H4", [("1", "3V3", ps), ("2", "TX", tx), ("3", "RX", rx), ("4", "GND", gnd)])])
        sub_v0 = _board("SUB_V0", "daughter", [_bc("SUB_V0", "P20", "H4", [("1", "3V3", pk), ("2", "RX", rx), ("3", "TX", tx), ("4", "GND", gnd)])])
        sub_v1 = _board("SUB_V1", "daughter", [_bc("SUB_V1", "P20", "H4", [("1", "3V3", pk), ("2", "TX", tx), ("3", "RX", rx), ("4", "GND", gnd)])])
        h = _h2(
            "HCUST", "P4", "XH-4", 4, [(f"WC{i}", str(i), str(i), 22, 3000, False) for i in range(1, 5)],
            e_a="MAIN_END", e_b="SUB_END", ref_a="P10", ref_b="P20",
        )
        ws = _ws("snap-cust", (host, sub_v0, sub_v1), (hdr, hsg), (h,))

        # Order only names SUB_V1; sibling SUB_V0 (connector P20, end SUB_END) appears in matrix without J1/B!
        order = WorkOrderV2(
            "cust-repin", "M_CUST", (TargetSpec("SUB_V1", "P20", "SUB_END", "required"),),
            host_connector_ref="P10", host_end_id="MAIN_END",
            candidate_harnesses=("HCUST",), movable_ends=frozenset({"SUB_END"}),
        )
        res = solve_v2(ws, order)
        self.assertEqual(res.verdict, "REPIN")
        self.assertEqual({c.target_board_id for c in res.matrix}, {"SUB_V0", "SUB_V1"})
        assert res.primary_solution is not None
        proof = recheck_v2(ws, order, res.primary_solution.candidate, res)
        self.assertTrue(proof.passed and proof.matrix_verified)

        # Tampering sibling SUB_V0's matrix cell MUST be caught by recheck_v2.
        tampered = tuple(
            replace(c, before_compatible=not c.before_compatible) if c.target_board_id == "SUB_V0" else c
            for c in res.matrix
        )
        with self.assertRaisesRegex(RecheckErrorV2, "矩阵复核失败"):
            recheck_v2(ws, order, res.primary_solution.candidate, replace(res, matrix=tampered))

        # UNSAT path with custom P10/P20 and MAIN_END/SUB_END must also pass matrix recheck.
        order_u = replace(order, order_id="cust-unsat", movable_ends=frozenset())
        res_u = solve_v2(ws, order_u)
        self.assertEqual(res_u.verdict, "UNSAT")
        proof_u = recheck_v2(ws, order_u, None, res_u)
        self.assertTrue(proof_u.passed and proof_u.matrix_verified)

    def test_same_board_multi_connector_matrix_repin_unsat_and_y_branch(self) -> None:
        hdr, hsg = _spec("H4", "XH", "header", 4, "P4"), _spec("P4", "XH", "housing", 4, "H4")
        ps, pk, gnd, tx, rx = _pwr("source", 3300, 1000, bus="PWR_3V3"), _pwr("sink", 3300, 400, bus="PWR_3V3"), _gnd(), _uart("tx"), _uart("rx")

        host = _board("HOST", "host", [_bc("HOST", "J1", "H4", [("1", "3V3", ps), ("2", "TX", tx), ("3", "RX", rx), ("4", "GND", gnd)])])
        c_j1 = _bc("SUB_DUAL", "J1", "H4", [("1", "3V3", pk), ("2", "RX", rx), ("3", "TX", tx), ("4", "GND", gnd)])
        c_j2 = _bc("SUB_DUAL", "J2", "H4", [("1", "3V3", pk), ("2", "TX", tx), ("3", "RX", rx), ("4", "GND", gnd)])
        sub_dual = _board("SUB_DUAL", "daughter", [c_j1, c_j2])
        h = _h2("HSTD", "P4", "XH-4", 4, [(f"W{i}", str(i), str(i), 22, 3000, False) for i in range(1, 5)])
        ws = _ws("snap-multi", (host, sub_dual), (hdr, hsg), (h,))

        # Order lists J1 optional (compatible before) and J2 required (needs repin) on the SAME board!
        order = WorkOrderV2(
            "multi-conn", "HOST",
            (TargetSpec("SUB_DUAL", "J1", "B", "optional"), TargetSpec("SUB_DUAL", "J2", "B", "required")),
            candidate_harnesses=("HSTD",), movable_ends=frozenset({"B"}),
        )
        res = solve_v2(ws, order)
        self.assertEqual((res.verdict, len(res.matrix)), ("REPIN", 2))
        by_ref = {c.before_hazard.connector_ref: c for c in res.matrix if c.before_hazard is not None}
        self.assertEqual(set(by_ref), {"J1", "J2"})
        self.assertTrue(by_ref["J1"].before_compatible and not by_ref["J1"].after_compatible and by_ref["J1"].regression_risk)
        self.assertTrue((not by_ref["J2"].before_compatible) and by_ref["J2"].after_compatible and by_ref["J2"].required)
        assert res.primary_solution is not None
        self.assertTrue(recheck_v2(ws, order, res.primary_solution.candidate, res).passed)

        # Stripping hazards from matrix cells still resolves J1 and J2 in sequence without hitting J1 twice.
        stripped = tuple(replace(c, before_hazard=None, after_hazard=None) for c in res.matrix)
        self.assertTrue(recheck_v2(ws, order, res.primary_solution.candidate, replace(res, matrix=stripped)).passed)

        # Tampering J2 compatibility must fail verification specifically on SUB_DUAL.J2.
        bad_j2 = tuple(
            replace(c, before_compatible=True) if c.before_hazard and c.before_hazard.connector_ref == "J2" else c
            for c in res.matrix
        )
        with self.assertRaisesRegex(RecheckErrorV2, "SUB_DUAL.J2"):
            recheck_v2(ws, order, res.primary_solution.candidate, replace(res, matrix=bad_j2))

        # UNSAT path with J1 optional + J2 required passes recheck (no false SOFT_POLICY error from J1).
        order_u = replace(order, order_id="multi-conn-u", movable_ends=frozenset())
        res_u = solve_v2(ws, order_u)
        self.assertEqual((res_u.verdict, len(res_u.matrix)), ("UNSAT", 2))
        self.assertTrue(recheck_v2(ws, order_u, None, res_u).passed)

        # Y-branch targeting TWO distinct connectors (J1 on B1, J2 on B2) on the SAME board!
        hdr6, hsg6 = _spec("H6", "XH", "header", 6, "P6"), _spec("P6", "XH", "housing", 6, "H6")
        u1_tx, u1_rx, u2_tx, u2_rx = _uart("tx", bus="U1"), _uart("rx", bus="U1"), _uart("tx", bus="U2"), _uart("rx", bus="U2")
        h_y = _board("HY", "host", [_bc("HY", "J1", "H6", [
            ("1", "3V3", ps), ("2", "U1_TX", u1_tx), ("3", "U1_RX", u1_rx),
            ("4", "U2_TX", u2_tx), ("5", "U2_RX", u2_rx), ("6", "GND", gnd),
        ])])
        sb = _board("SB_DUAL", "daughter", [
            _bc("SB_DUAL", "J1", "H4", [("1", "3V3", pk), ("2", "U1_RX", u1_rx), ("3", "U1_TX", u1_tx), ("4", "GND", gnd)]),
            _bc("SB_DUAL", "J2", "H4", [("1", "3V3", pk), ("2", "U2_TX", u2_tx), ("3", "U2_RX", u2_rx), ("4", "GND", gnd)]),
        ])
        hy_topo = HarnessTopologyV2(
            "HY_SAME",
            (HarnessEndV2("A", "P6", "XH-6", "HY", "J1", 6),
             HarnessEndV2("B1", "P4", "XH-4", "SB_DUAL", "J1", 4),
             HarnessEndV2("B2", "P4", "XH-4", "SB_DUAL", "J2", 4)),
            (ConductorV2("WP", (TerminalRef("A", "1", "J1"), TerminalRef("B1", "1", "J1"), TerminalRef("B2", "1", "J2"))),
             ConductorV2("W1", (TerminalRef("A", "2", "J1"), TerminalRef("B1", "2", "J1"))),
             ConductorV2("W2", (TerminalRef("A", "3", "J1"), TerminalRef("B1", "3", "J1"))),
             ConductorV2("W3", (TerminalRef("A", "4", "J1"), TerminalRef("B2", "2", "J2"))),
             ConductorV2("W4", (TerminalRef("A", "5", "J1"), TerminalRef("B2", "3", "J2"))),
             ConductorV2("WG", (TerminalRef("A", "6", "J1"), TerminalRef("B1", "4", "J1"), TerminalRef("B2", "4", "J2")))),
        )
        ws_y = _ws("snap-y-same", (h_y, sb), (hdr6, hsg6, hdr, hsg), (hy_topo,))
        ord_y = WorkOrderV2(
            "y-same-board", "HY",
            (TargetSpec("SB_DUAL", "J1", "B1", "required"), TargetSpec("SB_DUAL", "J2", "B2", "required")),
            candidate_harnesses=("HY_SAME",), movable_ends=frozenset({"B1", "B2"}),
        )
        res_y = solve_v2(ws_y, ord_y)
        self.assertEqual((res_y.verdict, len(res_y.matrix)), ("REPIN", 2))
        assert res_y.primary_solution is not None
        self.assertTrue(recheck_v2(ws_y, ord_y, res_y.primary_solution.candidate, res_y).passed)


class BoardInternalNetAndPowerParityTests(unittest.TestCase):
    """Item 2 (P0-3 + new P0): board-internal same-net merging, UNWIRED_SIGNAL_PIN & parallel power current parity."""

    def _pair_codes(self, ws: WorkspaceEvidenceV2, host_id: str, tgt_id: str, h: HarnessTopologyV2) -> tuple[set[str], set[str]]:
        haz = evaluate_board_pair_hazard(ws, host_id, tgt_id, h)
        tc = ws.get_board(tgt_id).get_connector("J1")
        _, rc_fds = _rc_simulate_assembly(ws, host_id, "J1", "A", {"B": tc}, h, report_board_id=tgt_id)
        return {f.code for f in haz.findings}, {f.code for f in rc_fds}

    def test_board_internal_same_net_conflicts_detected_by_both_solver_and_recheck(self) -> None:
        hdr, hsg = _spec("H4", "XH", "header", 4, "P4"), _spec("P4", "XH", "housing", 4, "H4")
        gnd, nc = _gnd(), _nc()

        # Subcase A: unwired pin 2 shares non-NC net SHARED_RX with wired pin 1, but tolerates only 1800 mV!
        host = _board("H", "host", [_bc("H", "J1", "H4", [("1", "TX", _uart("tx")), ("2", "NC2", nc), ("3", "NC3", nc), ("4", "GND", gnd)])])
        tgt = _board("T", "daughter", [_bc("T", "J1", "H4", [
            ("1", "SHARED_RX", _uart("rx", max_tol=3600)), ("2", "SHARED_RX", _uart("rx", max_tol=1800)),
            ("3", "NC3", nc), ("4", "GND", gnd),
        ])])
        h1 = _h2("H1", "P4", "XH-4", 4, [("W1", "1", "1", 22, 3000, False), ("W4", "4", "4", 22, 3000, False)])
        s_codes, r_codes = self._pair_codes(_ws("snap-ov", (host, tgt), (hdr, hsg), (h1,)), "H", "T", h1)
        self.assertIn("OVERVOLTAGE_INJECTION", s_codes)
        self.assertEqual(s_codes, r_codes)

        # Subcase B: two distinct host sources (V5_A, V5_B) shorted via target's single net V5_COMMON -> S0!
        host_b = _board("HB", "host", [_bc("HB", "J1", "H4", [
            ("1", "V5_A", _pwr("source", 5000, 2000)), ("2", "V5_B", _pwr("source", 5000, 2000)),
            ("3", "NC3", nc), ("4", "GND", gnd),
        ])])
        tgt_b = _board("TB", "daughter", [_bc("TB", "J1", "H4", [
            ("1", "V5_COMMON", _pwr("sink", 5000, 1000)), ("2", "V5_COMMON", _pwr("sink", 5000, 1000)),
            ("3", "NC3", nc), ("4", "GND", gnd),
        ])])
        h2 = _h2("H2", "P4", "XH-4", 4, [("W1", "1", "1", 22, 3000, False), ("W2", "2", "2", 22, 3000, False), ("W4", "4", "4", 22, 3000, False)])
        s_codes2, r_codes2 = self._pair_codes(_ws("snap-sc", (host_b, tgt_b), (hdr, hsg), (h2,)), "HB", "TB", h2)
        self.assertIn("POWER_SOURCE_CONTENTION", s_codes2)
        self.assertEqual(s_codes2, r_codes2)

    def test_board_internal_same_net_signal_pins_not_false_unwired(self) -> None:
        hdr, hsg = _spec("H4", "XH", "header", 4, "P4"), _spec("P4", "XH", "housing", 4, "H4")
        gnd, nc = _gnd(), _nc()
        tx0, rx0, tx1, rx1 = _uart("tx", bus="UART0"), _uart("rx", bus="UART0"), _uart("tx", bus="UART1"), _uart("rx", bus="UART1")

        host = _board("H", "host", [_bc("H", "J1", "H4", [("1", "HTX0", tx0), ("2", "HTX0", tx0), ("3", "HTX1", tx1), ("4", "GND", gnd)])])
        tgt_ok = _board("T_OK", "daughter", [_bc("T_OK", "J1", "H4", [("1", "SRX0", rx0), ("2", "SRX0", rx0), ("3", "NC3", nc), ("4", "GND", gnd)])])
        tgt_miss = _board("T_MISS", "daughter", [_bc("T_MISS", "J1", "H4", [("1", "SRX0", rx0), ("2", "SRX0", rx0), ("3", "SRX1", rx1), ("4", "GND", gnd)])])
        h = _h2("H2W", "P4", "XH-4", 4, [("W1", "1", "1", 22, 3000, False), ("W4", "4", "4", 22, 3000, False)])
        ws = _ws("snap-sig", (host, tgt_ok, tgt_miss), (hdr, hsg), (h,))
        self.assertEqual(self._pair_codes(ws, "H", "T_OK", h), (set(), set()))

        order = WorkOrderV2("sig-same-net", "H", (TargetSpec("T_OK", "J1", "B"),), candidate_harnesses=("H2W",))
        res = solve_v2(ws, order)
        self.assertEqual(res.verdict, "PASS")
        assert res.primary_solution is not None
        self.assertTrue(recheck_v2(ws, order, res.primary_solution.candidate, res).passed)
        self.assertEqual(self._pair_codes(ws, "H", "T_MISS", h), ({"UNWIRED_SIGNAL_PIN"}, {"UNWIRED_SIGNAL_PIN"}))

    def test_parallel_power_source_sink_current_parity(self) -> None:
        hdr = _spec("H4", "XH", "header", 4, "P4", rated_ma=6000, max_crimps=2)
        hsg = _spec("P4", "XH", "housing", 4, "H4", rated_ma=6000, max_crimps=2)
        gnd, nc = _gnd(), _nc()

        # 1. Same-net parallel sources (3A+3A=6A) vs same-net sinks (2.5A+2.5A=5A), 1x 6A wire -> PASS on both.
        host_6a = _board("H6", "host", [_bc("H6", "J1", "H4", [
            ("1", "5V", _pwr("source", 5000, 3000)), ("2", "5V", _pwr("source", 5000, 3000)), ("3", "GND", gnd), ("4", "GND", gnd),
        ])])
        tgt_5a = _board("T5", "daughter", [_bc("T5", "J1", "H4", [
            ("1", "5V", _pwr("sink", 5000, 2500)), ("2", "5V", _pwr("sink", 5000, 2500)), ("3", "GND", gnd), ("4", "GND", gnd),
        ])])
        h_6a = _h2("H6A", "P4", "XH-4", 4, [("W1", "1", "1", 18, 6000, False), ("W3", "3", "3", 18, 6000, False)])
        ws1 = _ws("snap-p1", (host_6a, tgt_5a), (hdr, hsg), (h_6a,))
        self.assertEqual(self._pair_codes(ws1, "H6", "T5", h_6a), (set(), set()))
        res1 = solve_v2(ws1, WorkOrderV2("p1", "H6", (TargetSpec("T5", "J1", "B"),), candidate_harnesses=("H6A",)))
        self.assertEqual(res1.verdict, "PASS")
        assert res1.primary_solution is not None
        self.assertTrue(recheck_v2(ws1, WorkOrderV2("p1", "H6", (TargetSpec("T5", "J1", "B"),), candidate_harnesses=("H6A",)), res1.primary_solution.candidate, res1).passed)

        # 2. Same-net parallel sources (2A+2A=4A < 5A sink) -> POWER_SOURCE_CURRENT_INSUFFICIENT on both.
        host_4a = _board("H4A", "host", [_bc("H4A", "J1", "H4", [
            ("1", "5V", _pwr("source", 5000, 2000)), ("2", "5V", _pwr("source", 5000, 2000)), ("3", "GND", gnd), ("4", "GND", gnd),
        ])])
        self.assertEqual(
            self._pair_codes(_ws("snap-p2", (host_4a, tgt_5a), (hdr, hsg), (h_6a,)), "H4A", "T5", h_6a),
            ({"POWER_SOURCE_CURRENT_INSUFFICIENT"}, {"POWER_SOURCE_CURRENT_INSUFFICIENT"}),
        )

        # 3. Distinct-net host sources (5V_A 3A, 5V_B 3A), only 5V_A wired -> 3A < 5A insufficient on both.
        host_sp = _board("HSP", "host", [_bc("HSP", "J1", "H4", [
            ("1", "5V_A", _pwr("source", 5000, 3000)), ("2", "5V_B", _pwr("source", 5000, 3000)), ("3", "GND", gnd), ("4", "GND", gnd),
        ])])
        self.assertEqual(
            self._pair_codes(_ws("snap-psp", (host_sp, tgt_5a), (hdr, hsg), (h_6a,)), "HSP", "T5", h_6a),
            ({"POWER_SOURCE_CURRENT_INSUFFICIENT"}, {"POWER_SOURCE_CURRENT_INSUFFICIENT"}),
        )

        # 4. Multi-crimp (2 wires on single 2A source pin) must NOT double-count source to 4A!
        host_mc = _board("HMC", "host", [_bc("HMC", "J1", "H4", [
            ("1", "5V", _pwr("source", 5000, 2000)), ("2", "NC2", nc), ("3", "GND", gnd), ("4", "GND", gnd),
        ])])
        tgt_mc = _board("TMC", "daughter", [_bc("TMC", "J1", "H4", [
            ("1", "5V", _pwr("sink", 5000, 1500)), ("2", "5V", _pwr("sink", 5000, 1500)), ("3", "GND", gnd), ("4", "GND", gnd),
        ])])
        h_mc = _h2("HMC", "P4", "XH-4", 4, [("W1", "1", "1", 20, 3000, False), ("W2", "1", "2", 20, 3000, False), ("W3", "3", "3", 20, 3000, False)])
        self.assertEqual(
            self._pair_codes(_ws("snap-p3", (host_mc, tgt_mc), (hdr, hsg), (h_mc,)), "HMC", "TMC", h_mc),
            ({"POWER_SOURCE_CURRENT_INSUFFICIENT"}, {"POWER_SOURCE_CURRENT_INSUFFICIENT"}),
        )

        # 5. Parked wire on host same-net must NOT inflate rail_carry!
        h_pk = _h2("HPARK", "P4", "XH-4", 4, [("W1", "1", "1", 20, 3000, False), ("W2", "2", "2", 20, 3000, True), ("W3", "3", "3", 18, 6000, False)])
        self.assertEqual(
            self._pair_codes(_ws("snap-p4", (host_6a, tgt_5a), (hdr, hsg), (h_pk,)), "H6", "T5", h_pk),
            ({"CURRENT_CAPACITY_EXCEEDED"}, {"CURRENT_CAPACITY_EXCEEDED"}),
        )


class YBranchCartesianAndL2MixedGaugeTests(unittest.TestCase):
    """Items 3 & 4: Y-branch full Cartesian product + cap downgrade, and L2 mixed-gauge escalation to L3."""

    def _build_y_branch_2x2(self, *, host_src_ma: int, wire_ma: int) -> tuple[WorkspaceEvidenceV2, WorkOrderV2]:
        hdr4, hsg4 = _spec("H4", "XH", "header", 4, "P4", rated_ma=5000), _spec("P4", "XH", "housing", 4, "H4", rated_ma=5000)
        hdr3, hsg3 = _spec("H3", "XH", "header", 3, "P3", rated_ma=5000), _spec("P3", "XH", "housing", 3, "H3", rated_ma=5000)
        gnd, u1_tx, u1_rx, u2_tx, u2_rx = _gnd(), _uart("tx", bus="UART1"), _uart("rx", bus="UART1"), _uart("tx", bus="UART2"), _uart("rx", bus="UART2")

        host = _board("HY_HOST", "host", [_bc("HY_HOST", "J1", "H4", [
            ("1", "5V", _pwr("source", 5000, host_src_ma)), ("2", "GND", gnd), ("3", "U1_TX", u1_tx), ("4", "U2_TX", u2_tx),
        ])])
        d = lambda bid, ma, rx: _board(bid, "daughter", [_bc(bid, "J1", "H3", [("1", "5V", _pwr("sink", 5000, ma)), ("2", "GND", gnd), ("3", "RX", rx)])])
        hy = HarnessTopologyV2(
            "HY_2X2",
            (HarnessEndV2("A", "P4", "XH-4", "HY_HOST", "J1", 4),
             HarnessEndV2("B1", "P3", "XH-3", "D1_LO", "J1", 3),
             HarnessEndV2("B2", "P3", "XH-3", "D2_LO", "J1", 3)),
            (ConductorV2("W_PWR", (TerminalRef("A", "1", "J1"), TerminalRef("B1", "1", "J1"), TerminalRef("B2", "1", "J1")), rated_current_ma=wire_ma),
             ConductorV2("W_GND", (TerminalRef("A", "2", "J1"), TerminalRef("B1", "2", "J1"), TerminalRef("B2", "2", "J1")), rated_current_ma=wire_ma),
             ConductorV2("W_U1", (TerminalRef("A", "3", "J1"), TerminalRef("B1", "3", "J1"))),
             ConductorV2("W_U2", (TerminalRef("A", "4", "J1"), TerminalRef("B2", "3", "J1")))),
        )
        ws = _ws("snap-y2x2", (host, d("D1_LO", 1000, u1_rx), d("D1_HI", 2000, u1_rx), d("D2_LO", 1000, u2_rx), d("D2_HI", 2000, u2_rx)), (hdr4, hsg4, hdr3, hsg3), (hy,))
        order = WorkOrderV2(
            "y2x2", "HY_HOST",
            (TargetSpec("D1_LO", "J1", "B1", "required"), TargetSpec("D1_HI", "J1", "B1", "required"),
             TargetSpec("D2_LO", "J1", "B2", "required"), TargetSpec("D2_HI", "J1", "B2", "required")),
            candidate_harnesses=("HY_2X2",), movable_ends=frozenset({"B1", "B2"}),
        )
        return ws, order

    def test_y_branch_cartesian_product_catches_cross_branch_conflict_and_cap_downgrades(self) -> None:
        # 3000 mA passes (LO,LO)=2A, (HI,LO)=3A, (LO,HI)=3A, but FAILS (HI,HI)=4A -> caught by full product!
        ws_fail, order_fail = self._build_y_branch_2x2(host_src_ma=3000, wire_ma=3000)
        res_fail = solve_v2(ws_fail, order_fail)
        self.assertEqual(res_fail.verdict, "UNSAT")
        self.assertIsNotNone(res_fail.unsat_certificate)
        assert res_fail.unsat_certificate is not None
        self.assertEqual(res_fail.unsat_certificate.stage, "ELECTRICAL_REDLINE")
        self.assertTrue(
            any(
                f.code in ("CURRENT_CAPACITY_EXCEEDED", "POWER_SOURCE_CURRENT_INSUFFICIENT")
                for f in res_fail.unsat_certificate.findings
            )
        )
        self.assertTrue(recheck_v2(ws_fail, order_fail, None, res_fail).passed)

        # Synthetic forged PASS result for the overloaded 2x2 Y-branch MUST still be blocked by recheck_v2!
        stock_fail = ws_fail.get_harness("HY_2X2")
        forged_cand = CandidateWiringV2(ws_fail.snapshot_id, stock_fail.harness_id, stock_fail, (), order_fail.order_id)
        forged_sol = SolveSolutionV2(
            1, stock_fail.harness_id, "PASS", ACTION_TIER_REUSE, 0, 0, 0, forged_cand, (),
            compatible_boards=("D1_LO", "D1_HI", "D2_LO", "D2_HI"),
        )
        forged_res = SolveResultV2(
            verdict="PASS", snapshot_id=ws_fail.snapshot_id, order_id=order_fail.order_id,
            solver_level="L3", solutions=(forged_sol,), optimality_proven=False,
        )
        with self.assertRaisesRegex(RecheckErrorV2, "CURRENT_CAPACITY_EXCEEDED|POWER_SOURCE_CURRENT_INSUFFICIENT"):
            recheck_v2(ws_fail, order_fail, forged_cand, forged_res)

        # 4000 mA passes all 4 Cartesian combinations.
        ws_ok, order_ok = self._build_y_branch_2x2(host_src_ma=4000, wire_ma=4000)
        res_ok = solve_v2(ws_ok, order_ok)
        self.assertEqual(res_ok.verdict, "PASS")
        assert res_ok.primary_solution is not None
        self.assertTrue(recheck_v2(ws_ok, order_ok, res_ok.primary_solution.candidate, res_ok).passed)

        # Exceeding max_y_branch_combos explicitly downgrades BOTH solve_v2 and recheck_v2 to NEEDS_CONFIRMATION.
        res_cap = solve_v2(ws_ok, order_ok, max_y_branch_combos=3)
        self.assertEqual(res_cap.verdict, "NEEDS_CONFIRMATION")
        self.assertEqual(res_cap.solutions, ())
        self.assertIn("NEEDS_CONFIRMATION", res_cap.reason)
        self.assertTrue(recheck_v2(ws_ok, order_ok, None, res_cap).passed)

        proof_cap = recheck_v2(ws_ok, order_ok, res_ok.primary_solution.candidate, res_ok, max_y_branch_combos=3)
        self.assertFalse(proof_cap.passed)
        self.assertEqual(proof_cap.verdict, "NEEDS_CONFIRMATION")
        self.assertIn("NEEDS_CONFIRMATION", proof_cap.detail)

        # Exceeding default cap (256) with 17x17=289 combos downgrades cleanly without materializing product.
        order_huge = replace(
            order_ok,
            targets=(tuple(TargetSpec("D1_LO", "J1", "B1", "required") for _ in range(17))
                     + tuple(TargetSpec("D2_LO", "J1", "B2", "required") for _ in range(17))),
        )
        res_huge = solve_v2(ws_ok, order_huge)
        self.assertEqual(res_huge.verdict, "NEEDS_CONFIRMATION")
        self.assertIn(str(DEFAULT_MAX_Y_BRANCH_COMBOS), res_huge.reason)
        self.assertTrue(recheck_v2(ws_ok, order_huge, None, res_huge).passed)

        proof_huge = recheck_v2(ws_ok, order_huge, res_ok.primary_solution.candidate, res_ok)
        self.assertFalse(proof_huge.passed)
        self.assertEqual(proof_huge.verdict, "NEEDS_CONFIRMATION")
        self.assertIn(str(DEFAULT_MAX_Y_BRANCH_COMBOS), proof_huge.detail)

    def test_l2_mixed_awg_and_mixed_rated_current_escalate_to_l3_and_solve(self) -> None:
        # Case A: Mixed AWG (cavs 1,2 accept AWG16..20; cavs 3,4 accept AWG22..28).
        ov = {"1": (5000, 16, 20, 1), "2": (5000, 16, 20, 1), "3": (1000, 22, 28, 1), "4": (1000, 22, 28, 1)}
        hdr, hsg = _spec("HYB4-H", "HYB", "header", 4, "HYB4-P", cav_overrides=ov), _spec("HYB4-P", "HYB", "housing", 4, "HYB4-H", cav_overrides=ov)
        ps, pk, gnd, tx, rx = _pwr("source", 24000, 5000, bus="PWR_24V"), _pwr("sink", 24000, 4000, bus="PWR_24V"), _gnd(), _uart("tx"), _uart("rx")

        host = _board("HM", "host", [_bc("HM", "J1", "HYB4-H", [("1", "24V", ps), ("2", "GND", gnd), ("3", "TX", tx), ("4", "RX", rx)])])
        tgt = _board("TM", "daughter", [_bc("TM", "J1", "HYB4-H", [("1", "24V", pk), ("2", "GND", gnd), ("3", "TX", tx), ("4", "RX", rx)])])
        h_awg = _h2("H_MIX_AWG", "HYB4-P", "HYB-4", 4, [
            ("W1", "1", "1", 18, 5000, False), ("W2", "2", "2", 18, 5000, False),
            ("W3", "3", "3", 24, 1000, False), ("W4", "4", "4", 24, 1000, False),
        ])
        ws_a = _ws("snap-mix-awg", (host, tgt), (hdr, hsg), (h_awg,))
        order_a = WorkOrderV2("mix-awg", "HM", (TargetSpec("TM", "J1", "B"),), candidate_harnesses=("H_MIX_AWG",), movable_ends=frozenset({"A", "B"}))
        self.assertEqual(
            _solve_l2_dual_or_flow(ws_a, order_a, h_awg, host.get_connector("J1"), [tgt.get_connector("J1")], order_a.targets, "B", is_primary_requested=True),
            ([], True),
        )
        res_a = solve_v2(ws_a, order_a)
        self.assertEqual((res_a.verdict, res_a.solver_level, res_a.optimality_proven), ("REPIN", "L3", True))
        assert res_a.primary_solution is not None
        self.assertEqual(res_a.primary_solution.moved_terminals, 2)
        self.assertTrue(recheck_v2(ws_a, order_a, res_a.primary_solution.candidate, res_a).passed)

        # Case B: Same AWG=22 on all wires, but conductors[0] is 1000 mA while PWR wire is 5000 mA (> 4000 mA sink).
        hdr_u, hsg_u = _spec("U4-H", "U4", "header", 4, "U4-P", rated_ma=5000), _spec("U4-P", "U4", "housing", 4, "U4-H", rated_ma=5000)
        host_b = _board("HMB", "host", [_bc("HMB", "J1", "U4-H", [("1", "TX", tx), ("2", "RX", rx), ("3", "24V", ps), ("4", "GND", gnd)])])
        tgt_b = _board("TMB", "daughter", [_bc("TMB", "J1", "U4-H", [("1", "TX", tx), ("2", "RX", rx), ("3", "24V", pk), ("4", "GND", gnd)])])
        h_ma = _h2("H_MIX_MA", "U4-P", "U4-4", 4, [
            ("W1", "1", "1", 22, 1000, False), ("W2", "2", "2", 22, 1000, False),
            ("W3", "3", "3", 22, 5000, False), ("W4", "4", "4", 22, 5000, False),
        ])
        ws_b = _ws("snap-mix-ma", (host_b, tgt_b), (hdr_u, hsg_u), (h_ma,))
        order_b = WorkOrderV2("mix-ma", "HMB", (TargetSpec("TMB", "J1", "B"),), candidate_harnesses=("H_MIX_MA",), movable_ends=frozenset({"A", "B"}))
        res_b = solve_v2(ws_b, order_b)
        self.assertEqual((res_b.verdict, res_b.solver_level, res_b.optimality_proven), ("REPIN", "L3", True))
        assert res_b.primary_solution is not None
        self.assertEqual(res_b.primary_solution.moved_terminals, 2)
        self.assertTrue(recheck_v2(ws_b, order_b, res_b.primary_solution.candidate, res_b).passed)


if __name__ == "__main__":
    unittest.main()
