"""P2 cross-batch regressions: bounded Y joint hazards and local-finding attribution."""

from __future__ import annotations

import unittest

from harness.contracts import (
    ConductorV2,
    HarnessEndV2,
    HarnessTopologyV2,
    TargetSpec,
    TerminalRef,
    WorkOrderV2,
)
from harness.recheck import recheck_v2
from harness.solver import solve_v2
from tests._fuzz_helpers import (
    attr_gnd,
    attr_pwr,
    attr_uart,
    make_board,
    make_board_conn,
    make_spec,
    make_ws,
)
from tests import test_solver_recheck_consistency as _consistency

_Y_HAZARD_CODES = frozenset({"CURRENT_CAPACITY_EXCEEDED", "POWER_SOURCE_CURRENT_INSUFFICIENT"})


def _y_local_fixture() -> tuple:
    hdr4 = make_spec("Y4H", "YH", "header", 4, "Y4P")
    hsg4 = make_spec("Y4P", "YH", "housing", 4, "Y4H")
    hdr3 = make_spec("Y3H", "YH", "header", 3, "Y3P")
    hsg3 = make_spec("Y3P", "YH", "housing", 3, "Y3H")
    host = make_board("YH", "host", [make_board_conn("YH", "J1", "Y4H", [
        ("1", "5V", attr_pwr("source", 5000, 3000)),
        ("2", "GND", attr_gnd()),
        ("3", "TX0", attr_uart("tx", "U0", 1800)),
        ("4", "TX1", attr_uart("tx", "U1", 1800)),
    ])])
    d1 = make_board("YD1", "daughter", [make_board_conn("YD1", "J1", "Y3H", [
        ("1", "5V", attr_pwr("sink", 5000, 500)),
        ("2", "GND", attr_gnd()),
        ("3", "RX0", attr_uart("rx", "U0", 1800)),
    ])])
    d2 = make_board("YD2", "daughter", [make_board_conn("YD2", "J1", "Y3H", [
        ("1", "5V", attr_pwr("sink", 5000, 500)),
        ("2", "GND", attr_gnd()),
        ("3", "RX1", attr_uart("rx", "U1", 1800)),
    ])])
    stock = HarnessTopologyV2("HY", (
        HarnessEndV2("A", "Y4P", "YH-4", "YH", "J1", 4),
        HarnessEndV2("B1", "Y3P", "YH-3", "YD1", "J1", 3),
        HarnessEndV2("B2", "Y3P", "YH-3", "YD2", "J1", 3),
    ), (
        ConductorV2("W_PWR", (TerminalRef("A", "1"), TerminalRef("B1", "1"), TerminalRef("B2", "1")),
                    awg=20, rated_current_ma=2000),
        ConductorV2("W_GND", (TerminalRef("A", "2"), TerminalRef("B1", "2"), TerminalRef("B2", "2")),
                    awg=20, rated_current_ma=2000),
        ConductorV2("W_TX0", (TerminalRef("A", "3"), TerminalRef("B1", "3")), awg=24, rated_current_ma=1500),
        # W_TX1 intentionally missing: only YD2 has a local unwired-signal finding.
    ))
    return make_ws("snap-p2-y", (host, d1, d2), (hdr4, hsg4, hdr3, hsg3), (stock,)), stock


class JointHazardTests(unittest.TestCase):
    """U9/U10: joint Y hazards cover same-end multi-target products and do not broadcast local findings."""

    def test_same_end_multi_target_product_detects_joint_overload(self) -> None:
        ws, order = _consistency.YBranchCartesianAndL2MixedGaugeTests._build_y_branch_2x2(
            None, host_src_ma=3000, wire_ma=3000,
        )
        res = solve_v2(ws, order)
        self.assertEqual(res.verdict, "UNSAT")
        codes = {f.code for h in res.before_hazards for f in h.findings}
        self.assertTrue(codes & _Y_HAZARD_CODES, codes)
        proof = recheck_v2(ws, order, None, res)
        self.assertTrue(proof.passed, proof.detail)
        rc_codes = {f.code for h in proof.before_hazards for f in h.findings}
        self.assertTrue(rc_codes & _Y_HAZARD_CODES, rc_codes)

    def test_local_unwired_finding_is_not_broadcast_to_other_target(self) -> None:
        ws, stock = _y_local_fixture()
        order = WorkOrderV2(
            "p2-y-local", "YH",
            (TargetSpec("YD1", "J1", "B1"), TargetSpec("YD2", "J1", "B2")),
            host_end_id="A", candidate_harnesses=(stock.harness_id,),
            movable_ends=frozenset({"B1", "B2"}),
        )
        res = solve_v2(ws, order)
        all_codes = {f.code for h in res.before_hazards for f in h.findings}
        self.assertIn("UNWIRED_SIGNAL_PIN", all_codes)
        yd1_codes = {f.code for h in res.before_hazards if h.board_id == "YD1" for f in h.findings}
        self.assertNotIn("UNWIRED_SIGNAL_PIN", yd1_codes)


if __name__ == "__main__":
    unittest.main()
