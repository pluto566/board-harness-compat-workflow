"""Every change to an unmated end must still refer to a real terminal position."""

import unittest
from dataclasses import replace

from cases.benchmarks.verified_eda import load_eda_case
from harness.contracts import ConductorV2, MoveOperation, TerminalRef
from harness.recheck import recheck_v2
from harness.solver import solve_v2


class UnassignedEndActionsTests(unittest.TestCase):
    def setUp(self):
        self.ws, self.order, _ = load_eda_case("cases/case01_reuse.json")
        self.stock = self.ws.inventory[0]
        self.end = replace(self.stock.ends[1], end_id="C", board_slot="not_in_order")

    def review(self, action, dest=None, *, permit=True, start="1", occupied=False, awg=22, crimp=""):
        wires = list(self.stock.conductors)
        if occupied:
            wires.append(ConductorV2("HELD", (TerminalRef("C", "2"),)))
        if action != "add":
            wires.append(ConductorV2("SPARE", (TerminalRef("C", start),)))
        stock = replace(self.stock, ends=(*self.stock.ends, self.end), conductors=tuple(wires))
        ws = replace(self.ws, inventory=(stock,))
        result = solve_v2(ws, self.order)
        self.assertEqual(result.verdict, "PASS")
        sol = result.primary_solution
        if action == "stay":
            return recheck_v2(ws, self.order, sol.candidate, result)

        # Give the forged action a matching cost, candidate, move list and matrix.
        model = self.order.cost_model
        if action == "add":
            order = replace(self.order, allow_add_wire=permit)
            cost = model.add_wire_cost
            wires.append(ConductorV2("SPARE", (TerminalRef("C", dest, crimp_part=crimp),), awg=awg))
        else:
            order = replace(self.order, allow_park_wire=True, movable_ends=frozenset("C" if permit else ""))
            cost = model.park_wire_cost if action == "park" else model.weight_for_end("C")
            wires[-1] = replace(wires[-1], terminals=(TerminalRef("C", dest or start, parked=action == "park"),))
        op = MoveOperation("SPARE", "C", action, None if action == "add" else start, dest, cost, 1)
        topo = replace(sol.candidate.topology, conductors=tuple(wires))
        candidate = replace(sol.candidate, moves=(op,), topology=topo)
        count = int(action == "move")
        solution = replace(sol, candidate=candidate, moves=(op,), verdict="REPIN", total_cost=cost,
                           moved_terminals=count, action_tier=4 if action in ("add", "park") else 2, dual_certificate=None)
        matrix = tuple(replace(cell, verdict="REPIN", moved_terminals=count, total_cost=cost) for cell in result.matrix)
        changed = replace(result, solutions=(solution,), matrix=matrix, verdict="REPIN",
                          solver_level="L3", optimality_proven=False)
        return recheck_v2(ws, order, candidate, changed, raise_on_fail=False)

    def test_authorization_does_not_create_a_cavity(self):
        for action in ("add", "move"):
            with self.subTest(action=action):
                proof = self.review(action, "99")
                self.assertFalse(proof.passed)
                self.assertIn("C:99", proof.detail)

    def test_legal_changes_require_permission_and_unchanged_spare_is_allowed(self):
        self.assertTrue(self.review("stay").passed)
        for action, dest in (("add", "2"), ("move", "2"), ("park", None)):
            with self.subTest(action=action):
                self.assertFalse(self.review(action, dest, permit=False).passed)
                self.assertTrue(self.review(action, dest).passed)

    def test_no_catalog_entry_cannot_be_replaced_with_a_circuit_count(self):
        for end in (replace(self.end, housing_part="UNKNOWN"), replace(self.end, circuits=1)):
            self.end = end
            self.assertTrue(self.review("stay").passed)
            for action in ("add", "move"):
                with self.subTest(action=action, part=end.housing_part, circuits=end.circuits):
                    self.assertFalse(self.review(action, "2").passed)

    def test_mechanical_pad_is_not_an_electrical_cavity(self):
        housing = self.ws.connector_catalog_map()[self.end.housing_part]
        pad = replace(housing.cavities[0], cavity_id="MP", mechanical_only=True, max_crimps=0)
        changed = replace(housing, cavities=(*housing.cavities, pad))
        self.ws = replace(self.ws, connectors=tuple(changed if p == housing else p for p in self.ws.connectors))
        for action in ("add", "move"):
            with self.subTest(action=action):
                self.assertFalse(self.review(action, "MP").passed)

    def test_installed_terminal_must_fit_the_unused_housing(self):
        for action in ("add", "move"):
            with self.subTest(action=action):
                self.assertFalse(self.review(action, "2", occupied=True).passed)
        for change in ({"awg": 18}, {"crimp": "OTHER"}):
            with self.subTest(change=change):
                self.assertFalse(self.review("add", "2", **change).passed)

    def test_nonexistent_source_cannot_be_moved_or_parked(self):
        for action, dest in (("move", "2"), ("park", None)):
            with self.subTest(action=action):
                self.assertFalse(self.review(action, dest, start="99").passed)


if __name__ == "__main__":
    unittest.main()
