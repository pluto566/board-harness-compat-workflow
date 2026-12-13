"""Candidate, matrix and mathematical evidence must cover the original request."""

import unittest
from dataclasses import replace

from cases.benchmarks.verified_eda import load_eda_case
from harness.contracts import DualCertificate, HallWitness, LockConstraint, SolveResultV2, UnsatCertificate
from harness.recheck import recheck_v2
from harness.solver import solve_v2


class RecheckCoverageTests(unittest.TestCase):
    def setUp(self):
        self.ws, self.order, _ = load_eda_case("cases/case02_repin.json")
        self.result = solve_v2(self.ws, self.order)
        self.sol = self.result.primary_solution
        self.cand = self.sol.candidate

    def assert_block(self, result, candidate=None, order=None):
        proof = recheck_v2(self.ws, order or self.order, candidate, result, raise_on_fail=False)
        self.assertFalse(proof.passed, proof)

    def test_candidate_source_identity_and_full_action_list(self):
        for bad in (replace(self.cand, source_order_id="old"),
                    replace(self.cand, moves=()), replace(self.cand, moves=self.cand.moves[:1])):
            with self.subTest(order=bad.source_order_id, moves=len(bad.moves)):
                self.assert_block(self.result, bad)
        self.assert_block(replace(self.result, order_id="old"), self.cand)
        self.assert_block(replace(self.result, verdict="PASS"), self.cand)
        self.assert_block(replace(self.result, solutions=(replace(self.sol, moves=()),)), self.cand)
        self.assert_block(self.result, self.cand, replace(self.order, candidate_harnesses=("H02",)))

    def test_forgery_in_both_move_lists_does_not_override_physical_delta(self):
        moves = self.sol.moves
        for bad in ((), (moves[0], moves[0]),
                    (replace(moves[0], from_cavity="4"), moves[1]),
                    (replace(moves[0], cost=200), replace(moves[1], cost=0))):
            with self.subTest(moves=bad):
                candidate = replace(self.cand, moves=bad)
                sol = replace(self.sol, candidate=candidate, moves=bad)
                self.assert_block(replace(self.result, solutions=(sol,)), candidate)

    def test_move_cannot_change_wire_or_end_hardware(self):
        topo = self.cand.topology
        for bad in (replace(topo, harness_id="other"),
                    replace(topo, conductors=(replace(topo.conductors[0], rated_current_ma=9000), *topo.conductors[1:])),
                    replace(topo, conductors=(replace(topo.conductors[0], max_cavity_span=10), *topo.conductors[1:])),
                    replace(topo, ends=(replace(topo.ends[0], notes="foreign"), topo.ends[1]))):
            cand = replace(self.cand, topology=bad)
            self.assert_block(replace(self.result, solutions=(replace(self.sol, candidate=cand),)), cand)

    def test_matrix_rejects_missing_duplicate_and_relabelled_cells(self):
        optional, required = self.result.matrix
        for bad in ((), (optional,), (required,), (required, required),
                    (optional, replace(required, required=False)),
                    (optional, replace(required, total_cost=0)),
                    (optional, replace(required, before_hazard=None)),
                    (optional, replace(required, target_board_id="UNKNOWN"))):
            with self.subTest(matrix=bad):
                self.assert_block(replace(self.result, matrix=bad), self.cand)

    def test_missing_both_matrix_hazards_is_not_verified(self):
        for case in ("case01_reuse", "case02_repin", "case03_unsat"):
            with self.subTest(case=case):
                _, order, _ = load_eda_case(f"cases/{case}.json", self.ws)
                result = solve_v2(self.ws, order)
                candidate = result.primary_solution.candidate if result.primary_solution else None
                matrix = tuple(replace(c, before_hazard=None, after_hazard=None) for c in result.matrix)
                self.assert_block(replace(result, matrix=matrix), candidate, order)

    def test_empty_and_truncated_duals_cannot_certify_the_assignment(self):
        d = self.sol.dual_certificate
        for bad in (None, DualCertificate("sap_dijkstra_johnson", (), (), (), (), 0),
                    replace(d, left_keys=d.left_keys[1:], dual_u=d.dual_u[1:]),
                    replace(d, left_keys=d.left_keys[:-1] + ("OTHER@B",)),
                    replace(d, algorithm="unknown"),
                    replace(d, right_keys=d.right_keys + ("B:5",), dual_v=d.dual_v + (0,))):
            with self.subTest(cert=bad):
                sol = replace(self.sol, dual_certificate=bad)
                self.assert_block(replace(self.result, solutions=(sol,)), self.cand)

    def test_compatible_stock_cannot_receive_a_forged_unsat(self):
        _, order, _ = load_eda_case("cases/case01_reuse.json", self.ws)
        bare = SolveResultV2("UNSAT", self.ws.snapshot_id, order.order_id)
        self.assert_block(bare, order=order)
        _, other, _ = load_eda_case("cases/case03_unsat.json", self.ws)
        result = solve_v2(self.ws, other)
        for stage in ("MECHANICAL", "SOFT_POLICY", "HARD_PHYSICAL", "ELECTRICAL_REDLINE"):
            with self.subTest(stage=stage):
                forged = replace(result, order_id=order.order_id, unsat_certificate=UnsatCertificate(stage, "fake"))
                self.assert_block(forged, order=order)
        self.assert_block(replace(result, unsat_certificate=None), order=other)
        self.assert_block(replace(result, matrix=()), order=other)
        self.assert_block(replace(result, matrix=result.matrix[:1]), order=other)

    def test_unrelated_hall_witness_cannot_certify_a_feasible_repin(self):
        blocked = replace(self.order, locks=(LockConstraint("physical", end_id="B", cavities=("2",)),))
        res = solve_v2(self.ws, blocked)
        hall = HallWitness(("H01-W2",), (), ("subB0", "subB1"))
        unrelated = UnsatCertificate("HARD_PHYSICAL", "fake", hall_witnesses=(hall,))
        self.assert_block(replace(res, unsat_certificate=unrelated))
        self.assert_block(res)

    def test_infeasibility_coverage_distinguishes_diagnostic_and_proof(self):
        _, order, _ = load_eda_case("cases/case03_unsat.json", self.ws)
        result = solve_v2(self.ws, order)
        proof = recheck_v2(self.ws, order, None, result)
        self.assertTrue(proof.infeasibility_verified)
        self.assertEqual(result.unsat_certificate.diagnosed_harness_id, "H01")
        self.assert_block(result, order=replace(order, candidate_harnesses=("H01", "H02")))

    def test_top_level_hazard_claims_and_budget_must_match_solution(self):
        false_hazard = replace(self.result.after_hazards[0], compatible=False)
        for bad in (replace(self.result, after_hazards=(false_hazard,)),
                    replace(self.result, after_hazards=()), replace(self.result, budget_exhausted=True)):
            with self.subTest(hazards=bad.after_hazards):
                self.assert_block(bad, self.cand)

    def test_recheck_rejects_a_target_signal_lock_bypassed_on_host(self):
        order = replace(self.order, movable_ends=frozenset({"A"}))
        res = solve_v2(self.ws, order)
        self.assertTrue(recheck_v2(self.ws, order, res.primary_solution.candidate, res).passed)
        for net in ("SUB_TX", "TYPO_TX"):
            locked = replace(order, locks=(LockConstraint("signal", nets=(net,)),))
            self.assert_block(res, res.primary_solution.candidate, locked)


if __name__ == "__main__":
    unittest.main()
