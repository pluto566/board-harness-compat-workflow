"""Solver/recheck parity for Y-branches and mixed-gauge L2."""

from __future__ import annotations

import unittest

from dataclasses import replace

from harness.contracts import (
    ACTION_TIER_REUSE,
    CandidateWiringV2,
    ConductorV2,
    HarnessEndV2,
    HarnessTopologyV2,
    SolveResultV2,
    SolveSolutionV2,
    TargetSpec,
    TerminalRef,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from harness.recheck import RecheckErrorV2, recheck_v2

from harness.recheck.matrix_check import DEFAULT_MAX_Y_BRANCH_COMBOS
from harness.solver import solve_v2
from harness.solver.l2_flow import _solve_l2_dual_or_flow

from tests.test_solver_recheck_consistency import _bc, _board, _gnd, _h2, _pwr, _spec, _uart, _ws

def _build_y_branch_2x2(*, host_src_ma: int, wire_ma: int) -> tuple[WorkspaceEvidenceV2, WorkOrderV2]:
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


class YBranchCartesianAndL2MixedGaugeTests(unittest.TestCase):
    """Items 3 & 4: Y-branch full Cartesian product + cap downgrade, and L2 mixed-gauge escalation to L3."""

    def test_y_branch_cartesian_product_catches_cross_branch_conflict_and_cap_downgrades(self) -> None:
        # 3000 mA passes (LO,LO)=2A, (HI,LO)=3A, (LO,HI)=3A, but FAILS (HI,HI)=4A -> caught by full product!
        ws_fail, order_fail = _build_y_branch_2x2(host_src_ma=3000, wire_ma=3000)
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
        ws_ok, order_ok = _build_y_branch_2x2(host_src_ma=4000, wire_ma=4000)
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
        hdr = _spec("HYB4-H", "HYB", "header", 4, "HYB4-P", rated_ma=5000, cav_overrides=ov)
        hsg = _spec("HYB4-P", "HYB", "housing", 4, "HYB4-H", rated_ma=5000, cav_overrides=ov)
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
