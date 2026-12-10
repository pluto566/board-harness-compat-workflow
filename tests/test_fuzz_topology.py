"""Fuzz regressions for board nets and multi-connector topologies."""

from __future__ import annotations

import unittest

from dataclasses import replace

from harness.contracts import (
    ConductorV2,
    HallWitness,
    HarnessEndV2,
    HarnessTopologyV2,
    TargetSpec,
    TerminalRef,
    UnsatCertificate,
    WorkOrderV2,
)
from harness.recheck import RecheckErrorV2, recheck_v2
from harness.solver import solve_v2

from tests.test_fuzz_bugfixes import _bc, _board, _gnd, _h2, _nc, _pwr, _spec, _uart, _ws


class FuzzTopologyRegressionTests(unittest.TestCase):

    def test_bug3_dual_end_board_internal_same_net_multi_pin_signal_no_false_unsat(self) -> None:
        """Bug 3: Host 1,2=HTX0 and Sub 1,2=SRX0 with single wire 1->1 under movable_ends={'A','B'}."""
        hdr, hsg = _spec("H4", "XH", "header", 4, "P4"), _spec("P4", "XH", "housing", 4, "H4")
        tx0, rx0, gnd, nc = _uart("tx", bus="UART0"), _uart("rx", bus="UART0"), _gnd(), _nc()

        host = _board(
            "H",
            "host",
            [_bc("H", "J1", "H4", [("1", "HTX0", tx0), ("2", "HTX0", tx0), ("3", "NC3", nc), ("4", "GND", gnd)])],
        )
        sub = _board(
            "S",
            "daughter",
            [_bc("S", "J1", "H4", [("1", "SRX0", rx0), ("2", "SRX0", rx0), ("3", "NC3", nc), ("4", "GND", gnd)])],
        )
        h_1sig = _h2("H1SIG", "P4", "XH-4", 4, [("W1", "1", "1", 22, 3000, False), ("W4", "4", "4", 22, 3000, False)])
        ws = _ws("snap-bug3", (host, sub), (hdr, hsg), (h_1sig,))

        order = WorkOrderV2(
            "bug3-min",
            "H",
            (TargetSpec("S", "J1", "B", "required"),),
            candidate_harnesses=("H1SIG",),
            movable_ends=frozenset({"A", "B"}),
        )
        res = solve_v2(ws, order)
        self.assertEqual(res.verdict, "PASS")
        assert res.primary_solution is not None
        self.assertEqual(res.primary_solution.moved_terminals, 0)
        self.assertTrue(recheck_v2(ws, order, res.primary_solution.candidate, res).passed)

        # Variant: single wire on 1->1 without GND pins at all (exact minimal 2-pin connector repro).
        hdr2, hsg2 = _spec("H2", "XH", "header", 2, "P2"), _spec("P2", "XH", "housing", 2, "H2")
        h2_b = _board("H2B", "host", [_bc("H2B", "J1", "H2", [("1", "HTX0", tx0), ("2", "HTX0", tx0)])])
        s2_b = _board("S2B", "daughter", [_bc("S2B", "J1", "H2", [("1", "SRX0", rx0), ("2", "SRX0", rx0)])])
        w1 = _h2("H_ONLY1", "P2", "XH-2", 2, [("W1", "1", "1", 22, 3000, False)])
        ws2 = _ws("snap-bug3-2p", (h2_b, s2_b), (hdr2, hsg2), (w1,))
        ord2 = WorkOrderV2(
            "bug3-2p",
            "H2B",
            (TargetSpec("S2B", "J1", "B", "required"),),
            candidate_harnesses=("H_ONLY1",),
            movable_ends=frozenset({"A", "B"}),
        )
        res2 = solve_v2(ws2, ord2)
        self.assertEqual(res2.verdict, "PASS")
        assert res2.primary_solution is not None
        self.assertTrue(recheck_v2(ws2, ord2, res2.primary_solution.candidate, res2).passed)

        # Variant: block has 2 same-net pins (SRX0 on 1,2) + 1 distinct net (SRX1 on 3), stock has W1(1->1), W2(2->2).
        # L2 must escalate to L3 rather than emitting false UNSAT on UNWIRED_SIGNAL_PIN for SRX1!
        host3 = _board(
            "H3",
            "host",
            [_bc("H3", "J1", "H4", [("1", "HTX0", tx0), ("2", "HTX0", tx0), ("3", "HTX0", tx0), ("4", "GND", gnd)])],
        )
        sub3 = _board(
            "S3",
            "daughter",
            [_bc("S3", "J1", "H4", [("1", "SRX0", rx0), ("2", "SRX0", rx0), ("3", "SRX1", rx0), ("4", "GND", gnd)])],
        )
        h3 = _h2(
            "H3W",
            "P4",
            "XH-4",
            4,
            [("W1", "1", "1", 22, 3000, False), ("W2", "2", "2", 22, 3000, False), ("W4", "4", "4", 22, 3000, False)],
        )
        ws3 = _ws("snap-bug3-esc", (host3, sub3), (hdr, hsg), (h3,))
        ord3 = WorkOrderV2(
            "bug3-esc",
            "H3",
            (TargetSpec("S3", "J1", "B", "required"),),
            candidate_harnesses=("H3W",),
            movable_ends=frozenset({"A", "B"}),
        )
        res3 = solve_v2(ws3, ord3)
        self.assertEqual(res3.verdict, "REPIN")
        assert res3.primary_solution is not None
        self.assertEqual(res3.primary_solution.moved_terminals, 1)
        self.assertTrue(recheck_v2(ws3, ord3, res3.primary_solution.candidate, res3).passed)

    def test_bug4_same_board_dual_required_connectors_hall_witness_and_recheck(self) -> None:
        """Bug 4: SUB.J2 + SUB.P3 on same board & end with inverted TX/RX -> Hall witness preserves connector_ref."""
        hdr, hsg = _spec("H4", "XH", "header", 4, "P4"), _spec("P4", "XH", "housing", 4, "H4")
        ps, pk, gnd, tx, rx = _pwr("source", 3300, 1000), _pwr("sink", 3300, 500), _gnd(), _uart("tx"), _uart("rx")

        host = _board(
            "MAIN",
            "host",
            [_bc("MAIN", "J1", "H4", [("1", "3V3", ps), ("2", "TX", tx), ("3", "RX", rx), ("4", "GND", gnd)])],
        )
        sub = _board(
            "SUB",
            "daughter",
            [
                _bc("SUB", "J2", "H4", [("1", "3V3", pk), ("2", "RX", rx), ("3", "TX", tx), ("4", "GND", gnd)]),
                _bc("SUB", "P3", "H4", [("1", "3V3", pk), ("2", "TX", tx), ("3", "RX", rx), ("4", "GND", gnd)]),
                _bc("SUB", "J4", "H4", [("1", "3V3", pk), ("2", "RX", rx), ("3", "TX", tx), ("4", "GND", gnd)]),
            ],
        )
        h = _h2(
            "HSUB",
            "P4",
            "XH-4",
            4,
            [(f"W{i}", str(i), str(i), 22, 3000, False) for i in range(1, 5)],
            e_a="MAIN",
            e_b="SUB1",
            ref_a="J1",
            ref_b="J2",
        )
        ws = _ws("snap-bug4", (host, sub), (hdr, hsg), (h,))

        # Minimal Repro 4: two conflicting required connectors on the same board SUB.
        order = WorkOrderV2(
            "bug4-dual-conn",
            "MAIN",
            (TargetSpec("SUB", "J2", "SUB1", "required"), TargetSpec("SUB", "P3", "SUB1", "required")),
            host_connector_ref="J1",
            host_end_id="MAIN",
            candidate_harnesses=("HSUB",),
            movable_ends=frozenset({"SUB1"}),
        )
        res = solve_v2(ws, order)
        self.assertEqual(res.verdict, "UNSAT")
        assert res.unsat_certificate is not None
        self.assertEqual(res.unsat_certificate.stage, "HARD_PHYSICAL")
        self.assertEqual(set(res.unsat_certificate.minimal_conflict_boards), {"SUB.J2", "SUB.P3"})
        self.assertTrue(res.unsat_certificate.hall_witnesses)
        self.assertEqual(set(res.unsat_certificate.hall_witnesses[0].target_boards), {"SUB.J2", "SUB.P3"})
        proof = recheck_v2(ws, order, None, res)
        self.assertTrue(proof.passed and proof.hall_verified)

        # Forged Hall witness citing ONLY SUB.P3 (feasible alone!) must still be caught by recheck_v2!
        forged_hw = HallWitness(
            left_set=res.unsat_certificate.hall_witnesses[0].left_set,
            right_neighbors=(),
            target_boards=("SUB.P3",),
            reason="forged-single-conn",
        )
        forged_res = replace(
            res,
            unsat_certificate=UnsatCertificate("HARD_PHYSICAL", "forged", hall_witnesses=(forged_hw,)),
        )
        with self.assertRaisesRegex(RecheckErrorV2, "伪造 Hall 见证集被拦截"):
            recheck_v2(ws, order, None, forged_res)

        # 3-connector same-board order (J2, P3, J4): QuickXplain shrinks to 2 conflicting connectors & recheck passes!
        order3 = replace(
            order,
            order_id="bug4-tri-conn",
            targets=(
                TargetSpec("SUB", "J2", "SUB1", "required"),
                TargetSpec("SUB", "P3", "SUB1", "required"),
                TargetSpec("SUB", "J4", "SUB1", "required"),
            ),
        )
        res3 = solve_v2(ws, order3)
        self.assertEqual(res3.verdict, "UNSAT")
        assert res3.unsat_certificate is not None
        self.assertEqual(len(res3.unsat_certificate.minimal_conflict_boards), 2)
        self.assertIn("SUB.P3", res3.unsat_certificate.minimal_conflict_boards)
        proof3 = recheck_v2(ws, order3, None, res3)
        self.assertTrue(proof3.passed and proof3.hall_verified)

    def test_bug5_y_branch_wire_host_terminal_not_first_in_terminals(self) -> None:
        """Bug 5: 3-end Y wire with terminals=(SUB1:2, MAIN:1, AUX2:1) must look up host by order.host_end_id."""
        hdr4, hsg4 = _spec("H4", "XH", "header", 4, "P4", rated_ma=5000), _spec("P4", "XH", "housing", 4, "H4", rated_ma=5000)
        hdr3, hsg3 = _spec("H3", "XH", "header", 3, "P3", rated_ma=5000), _spec("P3", "XH", "housing", 3, "H3", rated_ma=5000)
        gnd, u1_tx, u1_rx, u2_tx, u2_rx = _gnd(), _uart("tx", bus="U1"), _uart("rx", bus="U1"), _uart("tx", bus="U2"), _uart("rx", bus="U2")

        host = _board(
            "MAIN_B",
            "host",
            [
                _bc(
                    "MAIN_B",
                    "J1",
                    "H4",
                    [("1", "5V", _pwr("source", 5000, 4000)), ("2", "GND", gnd), ("3", "U1_TX", u1_tx), ("4", "U2_TX", u2_tx)],
                )
            ],
        )
        # On SUB1, 5V is at cavity 2 (NOT 1!), GND at 3, RX at 1. On AUX2, 5V is at 1, GND at 2, RX at 3.
        d1 = _board("D_SUB1", "daughter", [_bc("D_SUB1", "J1", "H3", [("1", "RX", u1_rx), ("2", "5V", _pwr("sink", 5000, 1000)), ("3", "GND", gnd)])])
        d2 = _board("D_AUX2", "daughter", [_bc("D_AUX2", "J1", "H3", [("1", "5V", _pwr("sink", 5000, 1000)), ("2", "GND", gnd), ("3", "RX", u2_rx)])])

        # Host end "MAIN" is intentionally placed in the MIDDLE (W_PWR) and LAST (W_GND, W_U1, W_U2)!
        hy = HarnessTopologyV2(
            "HY_ORDER",
            (
                HarnessEndV2("SUB1", "P3", "XH-3", "D_SUB1", "J1", 3),
                HarnessEndV2("MAIN", "P4", "XH-4", "MAIN_B", "J1", 4),
                HarnessEndV2("AUX2", "P3", "XH-3", "D_AUX2", "J1", 3),
            ),
            (
                ConductorV2("W_PWR", (TerminalRef("SUB1", "2", "J1"), TerminalRef("MAIN", "1", "J1"), TerminalRef("AUX2", "1", "J1")), rated_current_ma=4000),
                ConductorV2("W_GND", (TerminalRef("SUB1", "3", "J1"), TerminalRef("AUX2", "2", "J1"), TerminalRef("MAIN", "2", "J1")), rated_current_ma=4000),
                ConductorV2("W_U1", (TerminalRef("SUB1", "1", "J1"), TerminalRef("MAIN", "3", "J1"))),
                ConductorV2("W_U2", (TerminalRef("AUX2", "3", "J1"), TerminalRef("MAIN", "4", "J1"))),
            ),
        )
        ws = _ws("snap-bug5", (host, d1, d2), (hdr4, hsg4, hdr3, hsg3), (hy,))
        order = WorkOrderV2(
            "bug5-y-order",
            "MAIN_B",
            (TargetSpec("D_SUB1", "J1", "SUB1", "required"), TargetSpec("D_AUX2", "J1", "AUX2", "required")),
            host_connector_ref="J1",
            host_end_id="MAIN",
            candidate_harnesses=("HY_ORDER",),
            movable_ends=frozenset({"SUB1", "AUX2"}),
        )
        res = solve_v2(ws, order)
        self.assertEqual(res.verdict, "PASS")
        assert res.primary_solution is not None
        self.assertEqual(res.primary_solution.moved_terminals, 0)
        self.assertTrue(recheck_v2(ws, order, res.primary_solution.candidate, res).passed)

        # Also verify REPIN on AUX2 when AUX2:1 and AUX2:2 are swapped and MAIN is not first in terminals.
        hy_swap = replace(
            hy,
            harness_id="HY_ORDER_SWAP",
            conductors=(
                ConductorV2("W_PWR", (TerminalRef("SUB1", "2", "J1"), TerminalRef("MAIN", "1", "J1"), TerminalRef("AUX2", "2", "J1")), rated_current_ma=4000),
                ConductorV2("W_GND", (TerminalRef("SUB1", "3", "J1"), TerminalRef("AUX2", "1", "J1"), TerminalRef("MAIN", "2", "J1")), rated_current_ma=4000),
                ConductorV2("W_U1", (TerminalRef("SUB1", "1", "J1"), TerminalRef("MAIN", "3", "J1"))),
                ConductorV2("W_U2", (TerminalRef("AUX2", "3", "J1"), TerminalRef("MAIN", "4", "J1"))),
            ),
        )
        ws_swap = _ws("snap-bug5-swap", (host, d1, d2), (hdr4, hsg4, hdr3, hsg3), (hy_swap,))
        order_swap = replace(
            order,
            order_id="bug5-y-swap",
            candidate_harnesses=("HY_ORDER_SWAP",),
            allow_fix_miswired_protected=True,
        )
        res_swap = solve_v2(ws_swap, order_swap)
        self.assertEqual(res_swap.verdict, "REPIN")
        assert res_swap.primary_solution is not None
        self.assertEqual(res_swap.primary_solution.moved_terminals, 2)
        self.assertTrue(recheck_v2(ws_swap, order_swap, res_swap.primary_solution.candidate, res_swap).passed)


if __name__ == "__main__":
    unittest.main()
