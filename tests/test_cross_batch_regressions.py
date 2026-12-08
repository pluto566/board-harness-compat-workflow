"""Cross-batch invariants: park must not defeat empty locks; fixed-end empty locks must fail closed."""

from __future__ import annotations

import unittest

from harness.contracts import (
    ConductorV2,
    CostModel,
    HarnessEndV2,
    HarnessTopologyV2,
    LockConstraint,
    TargetSpec,
    TerminalRef,
    WorkOrderV2,
)
from harness.recheck import recheck_v2
from harness.solver import solve_v2
from tests._fuzz_helpers import (
    attr_gnd,
    attr_uart,
    make_board,
    make_board_conn,
    make_spec,
    make_ws,
)


def _dual_end_fixture(*, mixed_gauge: bool, host_empty_lock: bool) -> tuple:
    """Host A:1 carries a stock wire; target B:1 is a spare cavity; park is the tempting solution."""
    hdr = make_spec("H4", "XH", "header", 4, "P4")
    hsg = make_spec("P4", "XH", "housing", 4, "H4")
    host = make_board("HOST", "host", [
        make_board_conn("HOST", "J1", "H4", [
            ("1", "HTX", attr_uart("tx", "U1")),
            ("2", "GND", attr_gnd()),
            ("3", "HTX2", attr_uart("tx", "U2")),
            ("4", "GND2", attr_gnd()),
        ]),
    ])
    target = make_board("TGT", "daughter", [
        make_board_conn("TGT", "J1", "H4", [("2", "GND", attr_gnd())]),
    ])
    stock = HarnessTopologyV2(
        "H4_MIX",
        (HarnessEndV2("A", "P4", "XH-4", "HOST", "J1", 4),
         HarnessEndV2("B", "P4", "XH-4", "TGT", "J1", 4)),
        (
            ConductorV2("W1", (TerminalRef("A", "1", "J1"), TerminalRef("B", "1", "J1")),
                        awg=26 if mixed_gauge else 20, rated_current_ma=1500 if mixed_gauge else 3000),
            ConductorV2("W2", (TerminalRef("A", "2", "J1"), TerminalRef("B", "2", "J1")),
                        awg=20, rated_current_ma=3000),
        ),
    )
    ws = make_ws("snap-cross-park-empty", (host, target), (hdr, hsg), (stock,))
    locks = (LockConstraint(kind="empty", end_id="A", cavities=("1",)),) if host_empty_lock else ()
    order = WorkOrderV2(
        "cross-park-empty",
        "HOST",
        (TargetSpec("TGT", "J1", "B"),),
        host_end_id="A",
        candidate_harnesses=("H4_MIX",),
        movable_ends=frozenset({"A", "B"}),
        locks=locks,
        allow_park_wire=True,
        cost_model=CostModel(park_wire_cost=200, objective="min_moves"),
    )
    return ws, order


def _fixed_end_fixture() -> tuple:
    """Only B is movable; empty-locked A:1 still holds a stock wire -> the order is contradictory."""
    hdr = make_spec("H4", "XH", "header", 4, "P4")
    hsg = make_spec("P4", "XH", "housing", 4, "H4")
    host = make_board("HOST", "host", [
        make_board_conn("HOST", "J1", "H4", [
            ("1", "GND", attr_gnd()),
            ("2", "HTX", attr_uart("tx", "U1")),
            ("3", "SPARE", attr_gnd()),
            ("4", "SPARE2", attr_gnd()),
        ]),
    ])
    target = make_board("TGT", "daughter", [
        make_board_conn("TGT", "J1", "H4", [
            ("1", "GND", attr_gnd()),
            ("2", "RX", attr_uart("rx", "U1")),
        ]),
    ])
    stock = HarnessTopologyV2(
        "H4_STOCK",
        (HarnessEndV2("A", "P4", "XH-4", "HOST", "J1", 4),
         HarnessEndV2("B", "P4", "XH-4", "TGT", "J1", 4)),
        (
            ConductorV2("W1", (TerminalRef("A", "1", "J1"), TerminalRef("B", "1", "J1")), awg=20, rated_current_ma=3000),
            ConductorV2("W2", (TerminalRef("A", "2", "J1"), TerminalRef("B", "2", "J1")), awg=20, rated_current_ma=3000),
        ),
    )
    ws = make_ws("snap-cross-fixed-empty", (host, target), (hdr, hsg), (stock,))
    order = WorkOrderV2(
        "cross-fixed-empty",
        "HOST",
        (TargetSpec("TGT", "J1", "B"),),
        host_end_id="A",
        candidate_harnesses=("H4_STOCK",),
        movable_ends=frozenset({"B"}),
        locks=(LockConstraint(kind="empty", end_id="A", cavities=("1",)),),
        allow_park_wire=True,
    )
    return ws, order


class SolverRecheckConsistencyMixin:
    def _solve_checked(self, ws, order):  # type: ignore[no-untyped-def]
        res = solve_v2(ws, order)
        if res.verdict in ("PASS", "REPIN"):
            self.assertIsNotNone(res.primary_solution)
            proof = recheck_v2(ws, order, res.primary_solution.candidate, res)
            self.assertTrue(proof.passed, proof.detail)
        else:
            self.assertEqual(res.solutions, ())
            self.assertTrue(recheck_v2(ws, order, None, res).passed)
        return res


class ParkAndEmptyLockInvariantTests(SolverRecheckConsistencyMixin, unittest.TestCase):
    """F1: parking one end must never leave the other end inside an empty-locked cavity."""

    def test_l2_park_cannot_strand_host_terminal_in_empty_lock(self) -> None:
        ws, order = _dual_end_fixture(mixed_gauge=False, host_empty_lock=True)
        res = self._solve_checked(ws, order)
        self.assertEqual(res.verdict, "REPIN")
        sol = res.primary_solution
        self.assertIsNotNone(sol)
        assert sol is not None
        w1 = {t.end_id: (t.cavity_id, t.parked) for t in sol.candidate.topology.conductor_map()["W1"].terminals}
        self.assertNotEqual(w1["A"], ("1", False), w1)
        self.assertTrue(w1["B"][1], w1)

    def test_l3_park_cannot_strand_host_terminal_in_empty_lock(self) -> None:
        ws, order = _dual_end_fixture(mixed_gauge=True, host_empty_lock=True)
        res = self._solve_checked(ws, order)
        self.assertEqual(res.verdict, "REPIN")
        sol = res.primary_solution
        self.assertIsNotNone(sol)
        assert sol is not None
        w1 = {t.end_id: (t.cavity_id, t.parked) for t in sol.candidate.topology.conductor_map()["W1"].terminals}
        self.assertNotEqual(w1["A"], ("1", False), w1)
        self.assertTrue(w1["B"][1], w1)

    def test_l3_park_remains_legal_without_empty_lock(self) -> None:
        ws, order = _dual_end_fixture(mixed_gauge=True, host_empty_lock=False)
        res = self._solve_checked(ws, order)
        self.assertEqual(res.verdict, "REPIN")
        sol = res.primary_solution
        self.assertIsNotNone(sol)
        assert sol is not None
        self.assertEqual([(m.conductor_id, m.action, m.end_id) for m in sol.moves], [("W1", "park", "B")])


class FixedEndEmptyLockInvariantTests(SolverRecheckConsistencyMixin, unittest.TestCase):
    """F2: an empty lock that can never be vacated on a fixed end must fail closed, not return PASS."""

    def test_l1_fixed_end_empty_lock_fails_closed(self) -> None:
        ws, order = _fixed_end_fixture()
        res = self._solve_checked(ws, order)
        self.assertEqual(res.verdict, "NEEDS_CONFIRMATION")
        self.assertIsNone(res.primary_solution)
        self.assertTrue(
            any(i.code == "EMPTY_LOCK_FIXED_END_CONFLICT" for i in res.issues), res.issues
        )


if __name__ == "__main__":
    unittest.main()
