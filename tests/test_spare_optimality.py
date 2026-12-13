"""One-ended spares occupy real cavities even when no opposite pin is present."""

import unittest
from dataclasses import replace

from harness.contracts import CostModel, HallWitness, LockConstraint
from harness.recheck import recheck_v2
from harness.solver import solve_v2
from tests.test_b2_b3_regressions import _b2_order, _b2_workspace


def _spare(end, *, park=False, both=False):
    workspace, stock = _b2_workspace(4)
    wire = stock.conductors[2]
    spare = replace(wire, terminals=wire.terminals_on_end(end))
    stock = replace(stock, conductors=(*stock.conductors[:2], spare))
    order = _b2_order(
        "spare", movable=frozenset("AB" if both else end), allow_park_wire=park,
        cost_model=CostModel(objective="min_cost"),
    )
    lock = LockConstraint(kind="empty", end_id=end, cavities=("3",))
    return replace(workspace, inventory=(stock,)), replace(order, locks=(lock,))


class SpareOptimalityTests(unittest.TestCase):
    def assert_relocation(self, end, *, park, both):
        ws, order = _spare(end, park=park, both=both)
        result = solve_v2(ws, order)
        self.assertEqual(result.verdict, "REPIN")
        solution = result.primary_solution
        self.assertEqual((solution.total_cost, solution.moved_terminals), (100, 1))
        self.assertEqual(
            [(m.action, m.conductor_id, m.end_id, m.from_cavity, m.to_cavity) for m in solution.moves],
            [("move", "W3", end, "3", "4")],
        )
        self.assertTrue(result.optimality_proven)
        proof = recheck_v2(ws, order, solution.candidate, result)
        self.assertTrue(proof.passed)
        if not both:
            self.assertTrue(proof.dual_verified)

    def test_only_one_end_movable_parking_forbidden(self):
        for end in ("A", "B"):
            with self.subTest(end=end):
                self.assert_relocation(end, park=False, both=False)

    def test_relocating_costs_less_than_parking(self):
        for end in ("A", "B"):
            with self.subTest(end=end):
                self.assert_relocation(end, park=True, both=False)

    def test_dual_end_assignment_accounts_for_single_terminal(self):
        for end in ("A", "B"):
            for park in (False, True):
                with self.subTest(end=end, park=park):
                    self.assert_relocation(end, park=park, both=True)

    def test_spare_can_stay_if_no_lock(self):
        for end in ("A", "B"):
            with self.subTest(end=end):
                ws, locked = _spare(end)
                order = replace(locked, locks=())
                result = solve_v2(ws, order)
                self.assertEqual(result.verdict, "PASS")
                solution = result.primary_solution
                self.assertEqual((solution.total_cost, solution.moves), (0, ()))
                self.assertTrue(recheck_v2(ws, order, solution.candidate, result).dual_verified)

    def test_dual_must_cover_the_move_when_span_limit_is_removed(self):
        for end in ("A", "B"):
            with self.subTest(end=end):
                ws, order = _spare(end, park=True)
                immobile = replace(order, max_cavity_span=0)
                result = solve_v2(ws, immobile)
                parked = result.primary_solution
                self.assertEqual((parked.total_cost, parked.moves[0].action), (200, "park"))
                self.assertTrue(recheck_v2(ws, immobile, parked.candidate, result).dual_verified)
                # The parked candidate is still feasible, but its old dual misses a cheaper edge.
                proof = recheck_v2(ws, order, parked.candidate, result, raise_on_fail=False)
                self.assertFalse(proof.passed)
                self.assertIn("对偶", proof.detail)

    def test_exhaustion_cannot_certify_the_dual_end_problem(self):
        ws, order = _spare("B", both=True)
        result = solve_v2(ws, order, l3_node_budget=1)
        self.assertEqual(result.verdict, "NEEDS_CONFIRMATION")
        self.assertTrue(result.budget_exhausted)
        self.assertFalse(result.optimality_proven)
        self.assertIsNone(result.unsat_certificate)
        self.assertIsNone(result.primary_solution)

    def test_soft_locks_do_not_justify_incomplete_physical_hall_witness(self):
        ws, order = _spare("B")
        stock = ws.inventory[0]
        second = replace(stock.conductors[2], conductor_id="W4")
        stock = replace(stock, conductors=(*stock.conductors, second))
        ws = replace(ws, inventory=(stock,))
        order = replace(order, locks=(LockConstraint("empty", end_id="B", cavities=("3", "4")),))
        result = solve_v2(ws, order)
        self.assertEqual(result.verdict, "UNSAT")
        self.assertTrue(recheck_v2(ws, order, None, result).infeasibility_verified)
        # Omitting slot 4 falsely attributes the conflict to physical incompatibility.
        hall = HallWitness(("W3", "W4"), ("3",), ("b2tgt",))
        cert = replace(result.unsat_certificate, stage="HARD_PHYSICAL", hall_witnesses=(hall,))
        proof = recheck_v2(ws, order, None, replace(result, unsat_certificate=cert), raise_on_fail=False)
        self.assertFalse(proof.passed)
        self.assertIn("Hall", proof.detail)

    def test_no_edge_to_slot_that_cannot_accept_the_gauge(self):
        ws, order = _spare("A", park=True)
        header, shell = ws.connectors
        last = replace(header.cavities[3], min_awg=22)
        ws = replace(ws, connectors=(replace(header, cavities=(*header.cavities[:3], last)), shell))
        result = solve_v2(ws, order)
        sol = result.primary_solution
        self.assertEqual((sol.moves[0].action, sol.total_cost), ("park", 200))
        self.assertTrue(recheck_v2(ws, order, sol.candidate, result).dual_verified)

    def test_zero_move_budget_can_still_park_if_permitted(self):
        ws, initial = _spare("B", park=True)
        order = replace(initial, max_moved=0)
        result = solve_v2(ws, order)
        sol = result.primary_solution
        self.assertEqual(result.verdict, "REPIN")
        self.assertEqual((sol.moves[0].action, sol.total_cost), ("park", 200))
        self.assertTrue(recheck_v2(ws, order, sol.candidate, result).passed)

    def test_unchanged_spare_does_not_block_authorized_addition(self):
        ws, locked = _spare("B", both=True)
        stock = ws.inventory[0]
        stock = replace(stock, conductors=(stock.conductors[0], stock.conductors[2]))
        ws = replace(ws, inventory=(stock,))
        order = replace(locked, locks=(), allow_add_wire=True)
        result = solve_v2(ws, order)
        self.assertEqual(result.verdict, "REPIN")
        sol = result.primary_solution
        self.assertEqual([(m.action, m.end_id, m.to_cavity) for m in sol.moves],
                         [("add", "A", "2"), ("add", "B", "2")])
        self.assertTrue(recheck_v2(ws, order, sol.candidate, result).passed)
