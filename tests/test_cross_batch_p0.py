"""P0 cross-batch regressions: empty-lock UNSAT acceptance, Y host lock, negative-rail tolerance."""

from __future__ import annotations

import unittest

from harness.contracts import (
    BoardPinV2,
    ConductorV2,
    ElectricalAttr,
    HarnessEndV2,
    HarnessTopologyV2,
    LockConstraint,
    TargetSpec,
    TerminalRef,
    WorkOrderV2,
)
from harness.recheck import recheck_v2
from harness.recheck.rules import _rc_audit_merged_net
from harness.solver import solve_v2
from harness.solver.net_eval import evaluate_net_compatibility
from tests._fuzz_helpers import (
    attr_gnd,
    attr_nc,
    attr_pwr,
    attr_uart,
    make_board,
    make_board_conn,
    make_spec,
    make_ws,
)


def _pwr_pin(board_id: str, role: str, nom_mv: int, max_tol_mv: int | None) -> BoardPinV2:
    attr = ElectricalAttr(
        bus_group="P5V", protocol="PWR", role=role, voltage_nom_mv=nom_mv,
        voltage_min_mv=nom_mv, voltage_max_mv=nom_mv, max_tolerant_mv=max_tol_mv,
        isolation_domain="ISO0", signal_name="P5V",
    )
    return BoardPinV2(board_id, "J1", "1", "1", "P5V", attr)


class NegativeRailToleranceTests(unittest.TestCase):
    """U5: negative rails compare |tolerance| >= |nominal|, not signed algebra."""

    def _codes(self, source_mv: int, sink_mv: int, tol_mv: int | None) -> tuple[list[str], list[str]]:
        pins = (_pwr_pin("SRC", "source", source_mv, None), _pwr_pin("SNK", "sink", sink_mv, tol_mv))
        solver = [f.code for f in evaluate_net_compatibility(pins, board_id="SNK")]
        recheck = [f.code for f in _rc_audit_merged_net(pins, (), board_id="SNK")]
        return solver, recheck

    def test_negative_rail_tolerance_is_not_overvoltage(self) -> None:
        solver, recheck = self._codes(-5000, -5000, -6000)
        self.assertNotIn("OVERVOLTAGE_INJECTION", solver)
        self.assertNotIn("OVERVOLTAGE_INJECTION", recheck)
        self.assertEqual(sorted(solver), sorted(recheck))

    def test_positive_rail_overvoltage_is_still_detected(self) -> None:
        solver, recheck = self._codes(5000, 4000, 4000)
        self.assertIn("OVERVOLTAGE_INJECTION", solver)
        self.assertIn("OVERVOLTAGE_INJECTION", recheck)
        self.assertEqual(sorted(solver), sorted(recheck))


class EmptyLockUnsatAcceptanceTests(unittest.TestCase):
    """U3: an UNSAT forced by an unresolvable empty lock must survive recheck."""

    def _ws3(self) -> tuple:
        hdr = make_spec("C3H", "CH", "header", 3, "C3P")
        hsg = make_spec("C3P", "CH", "housing", 3, "C3H")
        host = make_board("C3", "host", [make_board_conn("C3", "J1", "C3H", [
            ("1", "GND", attr_gnd()),
            ("2", "TX", attr_uart("tx", "U")),
            ("3", "NC3", attr_nc()),
        ])])
        tgt = make_board("C3T", "daughter", [make_board_conn("C3T", "J1", "C3H", [
            ("1", "GND", attr_gnd()),
            ("2", "RX", attr_uart("rx", "U")),
            ("3", "NC3", attr_nc()),
        ])])
        stock = HarnessTopologyV2("HC3", (
            HarnessEndV2("A", "C3P", "CH-3", "C3", "J1", 3),
            HarnessEndV2("B", "C3P", "CH-3", "C3T", "J1", 3),
        ), (
            ConductorV2("W1", (TerminalRef("A", "1"), TerminalRef("B", "1")), awg=20, rated_current_ma=3000),
            ConductorV2("W2", (TerminalRef("A", "2"), TerminalRef("B", "2")), awg=22, rated_current_ma=3000),
            ConductorV2("W3", (TerminalRef("A", "3"), TerminalRef("B", "3")), awg=26, rated_current_ma=1500),
        ))
        return make_ws("snap-p0-c3", (host, tgt), (hdr, hsg), (stock,)), stock

    def test_empty_lock_unsat_is_accepted_by_recheck(self) -> None:
        ws, stock = self._ws3()
        order = WorkOrderV2(
            "p0-u3", "C3", (TargetSpec("C3T", "J1", "B"),),
            candidate_harnesses=(stock.harness_id,), movable_ends=frozenset({"B"}),
            locks=(LockConstraint(kind="empty", end_id="B", cavities=("3",)),),
        )
        res = solve_v2(ws, order)
        self.assertEqual(res.verdict, "UNSAT")
        proof = recheck_v2(ws, order, None, res)
        self.assertTrue(proof.passed, proof.detail)


class YBranchHostEmptyLockTests(unittest.TestCase):
    """U4: Y-branch solver never re-spaces the host end, even when declared movable."""

    def _y_clean(self) -> tuple:
        hdr4 = make_spec("Z4H", "ZH", "header", 4, "Z4P")
        hsg4 = make_spec("Z4P", "ZH", "housing", 4, "Z4H")
        hdr3 = make_spec("Z3H", "ZH", "header", 3, "Z3P")
        hsg3 = make_spec("Z3P", "ZH", "housing", 3, "Z3H")
        host = make_board("ZH", "host", [make_board_conn("ZH", "J1", "Z4H", [
            ("1", "5V", attr_pwr("source", 5000, 3000)),
            ("2", "GND", attr_gnd()),
            ("3", "TX0", attr_uart("tx", "U0", 1800)),
            ("4", "TX1", attr_uart("tx", "U1", 1800)),
        ])])
        d1 = make_board("ZD1", "daughter", [make_board_conn("ZD1", "J1", "Z3H", [
            ("1", "5V", attr_pwr("sink", 5000, 500)),
            ("2", "GND", attr_gnd()),
            ("3", "RX0", attr_uart("rx", "U0", 1800)),
        ])])
        d2 = make_board("ZD2", "daughter", [make_board_conn("ZD2", "J1", "Z3H", [
            ("1", "5V", attr_pwr("sink", 5000, 500)),
            ("2", "GND", attr_gnd()),
            ("3", "RX1", attr_uart("rx", "U1", 1800)),
        ])])
        stock = HarnessTopologyV2("HZ", (
            HarnessEndV2("A", "Z4P", "ZH-4", "ZH", "J1", 4),
            HarnessEndV2("B1", "Z3P", "ZH-3", "ZD1", "J1", 3),
            HarnessEndV2("B2", "Z3P", "ZH-3", "ZD2", "J1", 3),
        ), (
            ConductorV2("W_PWR", (TerminalRef("A", "1"), TerminalRef("B1", "1"), TerminalRef("B2", "1")),
                        awg=20, rated_current_ma=2000),
            ConductorV2("W_GND", (TerminalRef("A", "2"), TerminalRef("B1", "2"), TerminalRef("B2", "2")),
                        awg=20, rated_current_ma=2000),
            ConductorV2("W_TX0", (TerminalRef("A", "3"), TerminalRef("B1", "3")), awg=24, rated_current_ma=1500),
            ConductorV2("W_TX1", (TerminalRef("A", "4"), TerminalRef("B2", "3")), awg=24, rated_current_ma=1500),
        ))
        return make_ws("snap-p0-y", (host, d1, d2), (hdr4, hsg4, hdr3, hsg3), (stock,)), stock

    def test_y_host_empty_lock_fails_closed_even_if_host_movable(self) -> None:
        ws, stock = self._y_clean()
        order = WorkOrderV2(
            "p0-u4", "ZH",
            (TargetSpec("ZD1", "J1", "B1"), TargetSpec("ZD2", "J1", "B2")),
            host_end_id="A", candidate_harnesses=(stock.harness_id,),
            movable_ends=frozenset({"A", "B1", "B2"}),
            locks=(LockConstraint(kind="empty", end_id="A", cavities=("1",)),),
        )
        res = solve_v2(ws, order)
        self.assertEqual(res.verdict, "NEEDS_CONFIRMATION")
        self.assertIsNone(res.primary_solution)
        self.assertTrue(any(i.code == "EMPTY_LOCK_FIXED_END_CONFLICT" for i in res.issues), res.issues)
        self.assertTrue(recheck_v2(ws, order, None, res).passed)


if __name__ == "__main__":
    unittest.main()
