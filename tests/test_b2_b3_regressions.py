"""B2/B3 regressions: occupied empty-lock cavities and L1 bulk-redline escalation.

B2: an ``empty`` lock must keep the cavity empty in the final topology even when a
stock conductor already occupies it; the solver may not legalize ``cand == orig``.
The independent rechecker must reject any un-parked terminal left in that cavity.

B3: when a large single-end connector (num_l > 8, top_k == 1) yields only one L1
matching and assembly-wide redlines such as CURRENT_CAPACITY_EXCEEDED are hit, the
solver must escalate to L3 instead of returning a false UNSAT.
"""

from __future__ import annotations

import unittest
from dataclasses import replace

from harness.contracts import (
    ACTION_TIER_REUSE,
    CandidateWiringV2,
    ConductorV2,
    HarnessEndV2,
    HarnessTopologyV2,
    LockConstraint,
    SolveResultV2,
    SolveSolutionV2,
    TargetSpec,
    TerminalRef,
    WorkOrderV2,
    WorkspaceEvidenceV2,
)
from harness.recheck import RecheckErrorV2, recheck_v2
from harness.solver import solve_v2
from harness.solver.assembly_check import _assembly_findings_for_targets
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

_PROT = frozenset({"PWR", "GND"})


def _harness(
    harness_id: str,
    housing_part: str,
    circuits: int,
    wires: list[tuple[str, str, str, int, int]],
) -> HarnessTopologyV2:
    ends = (
        HarnessEndV2("A", housing_part, "", "HOST", "J1", circuits),
        HarnessEndV2("B", housing_part, "", "SUB", "J1", circuits),
    )
    conductors = tuple(
        ConductorV2(
            cid,
            (TerminalRef("A", ca, "J1"), TerminalRef("B", cb, "J1")),
            awg=awg,
            rated_current_ma=ma,
        )
        for cid, ca, cb, awg, ma in wires
    )
    return HarnessTopologyV2(harness_id, ends, conductors)


def _b2_workspace(signal_circuits: int = 6) -> tuple[WorkspaceEvidenceV2, HarnessTopologyV2]:
    hdr = make_spec("B2H6", "B2S", "header", signal_circuits, "B2P6")
    hsg = make_spec("B2P6", "B2S", "housing", signal_circuits, "B2H6")
    host = make_board(
        "b2host",
        "host",
        [
            make_board_conn(
                "b2host",
                "J1",
                "B2H6",
                [
                    ("1", "GND", attr_gnd()),
                    ("2", "TX0", attr_uart("tx", "UART0")),
                    *[(str(i), f"NC{i}", attr_nc()) for i in range(3, signal_circuits + 1)],
                ],
            )
        ],
    )
    target = make_board(
        "b2tgt",
        "daughter",
        [
            make_board_conn(
                "b2tgt",
                "J1",
                "B2H6",
                [
                    ("1", "GND", attr_gnd()),
                    ("2", "RX0", attr_uart("rx", "UART0")),
                    *[(str(i), f"NC{i}", attr_nc()) for i in range(3, signal_circuits + 1)],
                ],
            )
        ],
    )
    stock = _harness(
        "H_B2",
        "B2P6",
        signal_circuits,
        [
            ("W1", "1", "1", 20, 3000),
            ("W2", "2", "2", 20, 3000),
            ("W3", "3", "3", 20, 3000),
        ],
    )
    ws = make_ws("snap-b2", (host, target), (hdr, hsg), (stock,), _PROT)
    return ws, stock


def _b2_order(order_id: str, *, movable: frozenset[str], **kwargs: object) -> WorkOrderV2:
    return WorkOrderV2(
        order_id,
        "b2host",
        (TargetSpec("b2tgt", "J1", "B"),),
        candidate_harnesses=("H_B2",),
        movable_ends=movable,
        locks=(LockConstraint(kind="empty", end_id="B", cavities=("3",)),),
        **kwargs,
    )


class EmptyLockOccupiedCavityTests(unittest.TestCase):
    """B2: empty lock must evict the original occupant and recheck must enforce it."""

    def test_l1_occupied_empty_lock_moves_out_and_forged_pass_is_rejected(self) -> None:
        ws, stock = _b2_workspace(6)
        order = _b2_order("b2-l1", movable=frozenset({"B"}))

        res = solve_v2(ws, order)
        self.assertEqual(res.verdict, "REPIN")
        assert res.primary_solution is not None
        self.assertEqual(res.primary_solution.moved_terminals, 1)
        new_map = res.primary_solution.candidate.topology.conductor_map()
        w3_b = next(t for t in new_map["W3"].terminals if t.end_id == "B" and not t.parked)
        self.assertNotEqual(w3_b.cavity_id, "3")
        self.assertTrue(recheck_v2(ws, order, res.primary_solution.candidate, res).passed)

        # Manually forged PASS candidate that leaves W3 in the empty-locked cavity B:3.
        forged_cand = CandidateWiringV2(ws.snapshot_id, stock.harness_id, stock, (), order.order_id)
        forged_sol = SolveSolutionV2(
            1, stock.harness_id, "PASS", ACTION_TIER_REUSE, 0, 0, 0, forged_cand, (),
        )
        forged_res = SolveResultV2(
            verdict="PASS",
            snapshot_id=ws.snapshot_id,
            order_id=order.order_id,
            solver_level="L1",
            solutions=(forged_sol,),
        )
        with self.assertRaisesRegex(RecheckErrorV2, "空锁孔"):
            recheck_v2(ws, order, forged_cand, forged_res)

    def test_l2_dual_end_occupied_empty_lock_moves_out_and_rechecks(self) -> None:
        ws, _stock = _b2_workspace(4)
        order = _b2_order("b2-l2", movable=frozenset({"A", "B"}))

        res = solve_v2(ws, order)
        self.assertEqual((res.verdict, res.solver_level), ("REPIN", "L2"))
        assert res.primary_solution is not None
        self.assertEqual(res.primary_solution.moved_terminals, 1)
        new_map = res.primary_solution.candidate.topology.conductor_map()
        w3 = new_map["W3"]
        self.assertEqual(next(t for t in w3.terminals if t.end_id == "A").cavity_id, "3")
        self.assertEqual(next(t for t in w3.terminals if t.end_id == "B").cavity_id, "4")
        self.assertTrue(recheck_v2(ws, order, res.primary_solution.candidate, res).passed)

    def test_l3_dual_end_occupied_empty_lock_moves_out_after_escalation(self) -> None:
        ws, stock = _b2_workspace(4)
        # Mixed gauges force L2 to escalate to the exact L3 branch-and-bound.
        stock = replace(
            stock,
            conductors=tuple(
                replace(c, awg=20 if c.conductor_id == "W1" else 26) for c in stock.conductors
            ),
        )
        ws = replace(ws, inventory=(stock,))
        order = _b2_order("b2-l3", movable=frozenset({"A", "B"}))

        res = solve_v2(ws, order)
        self.assertEqual((res.verdict, res.solver_level), ("REPIN", "L3"))
        assert res.primary_solution is not None
        self.assertEqual(res.primary_solution.moved_terminals, 1)
        new_map = res.primary_solution.candidate.topology.conductor_map()
        self.assertEqual(next(t for t in new_map["W3"].terminals if t.end_id == "B").cavity_id, "4")
        self.assertTrue(recheck_v2(ws, order, res.primary_solution.candidate, res).passed)

    def test_l1_occupied_empty_lock_parks_when_no_other_cavity(self) -> None:
        ws, _stock = _b2_workspace(3)
        order = _b2_order("b2-park", movable=frozenset({"B"}), allow_park_wire=True)

        res = solve_v2(ws, order)
        self.assertEqual(res.verdict, "REPIN")
        assert res.primary_solution is not None
        self.assertEqual(res.primary_solution.moved_terminals, 0)
        self.assertTrue(any(m.action == "park" for m in res.primary_solution.moves))
        new_map = res.primary_solution.candidate.topology.conductor_map()
        w3_b = next(t for t in new_map["W3"].terminals if t.end_id == "B")
        self.assertTrue(w3_b.parked)
        self.assertEqual(res.primary_solution.total_cost, order.cost_model.park_wire_cost)
        self.assertTrue(recheck_v2(ws, order, res.primary_solution.candidate, res).passed)


def _b3_workspace() -> tuple[WorkspaceEvidenceV2, HarnessTopologyV2, WorkOrderV2]:
    channels = 9
    circuits = channels + 2
    # Target cavity "1" is rated only 500 mA; moving the 20AWG/3000mA wire to
    # the parallel 5V cavity "2" (3000 mA) is the only way to lift the rail carry.
    overrides_hdr = {"1": (3000, 18, 26, 1)}
    overrides_tgt = {"1": (500, 20, 26, 1), "2": (3000, 18, 26, 1)}
    hdr = make_spec("B3H11", "B3S", "header", circuits, "B3P11", cav_overrides=overrides_hdr)
    tgt_spec = make_spec("B3T11", "B3S", "header", circuits, "B3P11", cav_overrides=overrides_tgt)
    # Both ends use this housing. Only the target header limits pin 1 to 500 mA.
    hsg = make_spec("B3P11", "B3S", "housing", circuits, "B3H11", cav_overrides=overrides_hdr)

    host_defs = [("1", "5V", attr_pwr("source", 5000, 3000))]
    target_defs = [("1", "5V", attr_pwr("sink", 5000, 2000)), ("2", "5V", attr_pwr("sink", 5000, 500))]
    for idx in range(1, channels + 1):
        host_defs.append((str(idx + 1), f"CH{idx}", attr_uart("tx", f"CH{idx}")))
        target_defs.append((str(idx + 2), f"CH{idx}", attr_uart("rx", f"CH{idx}")))

    host = make_board("b3host", "host", [make_board_conn("b3host", "J1", "B3H11", host_defs)])
    target = make_board("b3tgt", "daughter", [make_board_conn("b3tgt", "J1", "B3T11", target_defs)])

    wires = [("W_PWR", "1", "1", 20, 3000)]
    wires += [(f"W_CH{idx}", str(idx + 1), str(idx + 2), 26, 500) for idx in range(1, channels + 1)]
    stock = _harness("H_B3", "B3P11", circuits, wires)
    ws = make_ws("snap-b3", (host, target), (hdr, tgt_spec, hsg), (stock,), _PROT)
    order = WorkOrderV2(
        "b3-l1",
        "b3host",
        (TargetSpec("b3tgt", "J1", "B"),),
        candidate_harnesses=("H_B3",),
        movable_ends=frozenset({"B"}),
        # A single-end repin order that explicitly allows moving power wires.
        protected_signals=frozenset(),
    )
    return ws, stock, order


class L1BulkRedlineEscalationTests(unittest.TestCase):
    """B3: L1 single-end capacity redline must escalate to L3 instead of false UNSAT."""

    def test_moving_target_cannot_bypass_a_limited_shared_housing(self) -> None:
        ws, _, order = _b3_workspace()
        header, target, housing = ws.connectors
        weak = replace(housing, cavities=target.cavities)
        ws = replace(ws, connectors=(header, target, weak))
        result = solve_v2(ws, order)
        self.assertEqual(result.verdict, "UNSAT")
        self.assertTrue(recheck_v2(ws, order, None, result).passed)

    def test_ten_pin_mixed_gauge_capacity_redline_escalates_and_solves(self) -> None:
        ws, stock, order = _b3_workspace()

        # Sanity: the stock topology itself carries an assembly-wide capacity redline.
        stock_codes = {
            f.code for f in _assembly_findings_for_targets(ws, order, stock, order.targets)
        }
        self.assertIn("CURRENT_CAPACITY_EXCEEDED", stock_codes)

        res = solve_v2(ws, order)
        self.assertEqual((res.verdict, res.solver_level), ("REPIN", "L3"))
        self.assertTrue(res.optimality_proven)
        assert res.primary_solution is not None
        self.assertEqual(res.primary_solution.moved_terminals, 1)
        new_map = res.primary_solution.candidate.topology.conductor_map()
        pwr_b = next(t for t in new_map["W_PWR"].terminals if t.end_id == "B" and not t.parked)
        self.assertEqual(pwr_b.cavity_id, "2")
        proof = recheck_v2(ws, order, res.primary_solution.candidate, res)
        self.assertTrue(proof.passed, proof.detail)


if __name__ == "__main__":
    unittest.main()
