"""Extra permissions cannot invalidate a feasible inventory-only witness."""

import unittest
from dataclasses import replace

from cases.benchmarks.verified_eda import load_eda_case
from cases.benchmarks.y_branch_dual import y_branch_dual_daughter
from harness.contracts import LockConstraint, UnsatCertificate
from harness.io_utils import json_bytes, sha256_bytes
from harness.recheck import RecheckErrorV2, recheck_v2
from harness.recheck.infeasibility import verify_infeasibility
from harness.solver import solve_v2


class InfeasibilityWitnessTests(unittest.TestCase):
    def setUp(self):
        self.ws, self.order, _ = load_eda_case("cases/case02_repin.json")
        self.locked = replace(self.order, locks=(LockConstraint("physical", end_id="B", cavities=("2",)),))
        self.blocked = solve_v2(self.ws, self.locked)
        self.assertEqual(self.blocked.verdict, "UNSAT")

    def assert_counterexample(self, workspace, order, blocked, witness):
        self.assertEqual(witness.verdict, "REPIN")
        self.assertEqual(witness.primary_solution.total_cost, 200)
        self.assertTrue(recheck_v2(workspace, order, witness.primary_solution.candidate, witness).passed)
        cert = UnsatCertificate(
            "SOFT_POLICY", "synthetic claim", diagnosed_harness_id=blocked.unsat_certificate.diagnosed_harness_id,
            order_sha256=sha256_bytes(json_bytes(order.to_dict())),
        )
        forged = replace(blocked, unsat_certificate=cert)
        proof = recheck_v2(workspace, order, None, forged, raise_on_fail=False)
        self.assertFalse(proof.passed, proof.detail)
        self.assertIn("可行改针", proof.detail)
        self.assertIsNone(proof.infeasibility_verified)

    def test_repin_still_refutes_unsat_with_additional_permissions(self):
        for flags in ({}, {"allow_adapter": True}, {"allow_rehouse": True}, {"allow_add_wire": True},
                      {"allow_adapter": True, "allow_rehouse": True, "allow_add_wire": True, "allow_park_wire": True}):
            with self.subTest(flags=flags):
                order = replace(self.order, **flags)
                self.assert_counterexample(self.ws, order, self.blocked, solve_v2(self.ws, order))

    def test_y_host_only_witness_survives_additional_permissions(self):
        ws, base = y_branch_dual_daughter()
        base = replace(base, movable_ends=frozenset({"A"}))
        blocked = solve_v2(ws, replace(base, movable_ends=frozenset()))
        self.assertEqual(blocked.verdict, "UNSAT")
        witness = solve_v2(ws, base)
        for permission in ("allow_adapter", "allow_rehouse", "allow_add_wire"):
            with self.subTest(permission=permission):
                order = replace(base, **{permission: True})
                self.assert_counterexample(ws, order, blocked, witness)

    def test_mismatched_first_stock_cannot_hide_a_later_repin(self):
        h01, h02 = self.ws.inventory
        wrong = replace(h02, ends=(h02.ends[0], replace(h02.ends[1], circuits=5)))
        ws = replace(self.ws, inventory=(wrong, h01))
        order = replace(self.order, inventory_mode="candidate_pool", candidate_harnesses=("H02", "H01"),
                        allow_adapter=True)
        blocked = solve_v2(ws, replace(order, locks=self.locked.locks))
        self.assertEqual(blocked.verdict, "UNSAT")
        witness = solve_v2(ws, order)
        self.assertEqual(witness.primary_solution.harness_id, "H01")
        self.assert_counterexample(ws, order, blocked, witness)

    def test_inventory_exhaustion_does_not_cover_unsupported_operations(self):
        self.assertTrue(recheck_v2(self.ws, self.locked, None, self.blocked).infeasibility_verified)
        for flags in ({"allow_adapter": True}, {"allow_rehouse": True}, {"allow_add_wire": True},
                      {"inventory_mode": "new_build_allowed"}):
            with self.subTest(flags=flags):
                order = replace(self.locked, **flags)
                result = solve_v2(self.ws, order)
                self.assertEqual(result.verdict, "UNSAT")
                proof = recheck_v2(self.ws, order, None, result)
                self.assertIsNone(proof.infeasibility_verified)
                self.assertIn("未独立证明无解", proof.detail)

    def test_mechanical_mismatch_cannot_prove_adapter_or_rehousing_infeasible(self):
        stock = self.ws.inventory[0]
        wrong = replace(stock, ends=(stock.ends[0], replace(stock.ends[1], circuits=5)))
        ws = replace(self.ws, inventory=(wrong, *self.ws.inventory[1:]))
        for flags in ({}, {"allow_adapter": True}, {"allow_rehouse": True}):
            with self.subTest(flags=flags):
                order = replace(self.order, **flags)
                result = solve_v2(ws, order)
                self.assertEqual(result.unsat_certificate.stage, "MECHANICAL")
                proof = recheck_v2(ws, order, None, result)
                self.assertIs(proof.infeasibility_verified, None if flags else True)

    def test_unknown_connector_cannot_certify_infeasibility(self):
        for missing in ("B4B-XH-A", "XHP-4"):
            with self.subTest(missing=missing):
                ws = replace(self.ws, connectors=tuple(c for c in self.ws.connectors if c.part_number != missing))
                proof = recheck_v2(ws, self.locked, None, self.blocked, raise_on_fail=False)
                self.assertFalse(proof.passed)
                self.assertIsNone(proof.infeasibility_verified)

    def test_first_mismatch_does_not_mask_unknown_mechanical_evidence(self):
        stock = self.ws.inventory[0]
        wrong = replace(stock, ends=(replace(stock.ends[0], housing_part="UNKNOWN-A"),
                                     replace(stock.ends[1], circuits=5)))
        ws = replace(self.ws, inventory=(wrong, *self.ws.inventory[1:]))
        with self.assertRaisesRegex(RecheckErrorV2, "规格待确认"):
            verify_infeasibility(ws, self.locked, wrong, self.blocked, cap=1)

    def test_large_search_keeps_diagnostic_scope(self):
        # Eight movable terminals, four choices each, above the independent enumeration limit.
        _, base, _ = load_eda_case("cases/case03_unsat.json", self.ws)
        order = replace(base, movable_ends=frozenset({"A", "B"}), locks=(), protected_signals=frozenset())
        result = solve_v2(self.ws, order)
        self.assertEqual(result.verdict, "UNSAT")
        proof = recheck_v2(self.ws, order, None, result)
        self.assertTrue(proof.passed)
        self.assertIsNone(proof.infeasibility_verified)
        self.assertIn("未独立证明无解", proof.detail)

    def test_exhausted_search_is_rejected_even_with_more_permissions(self):
        order = replace(self.locked, allow_adapter=True)
        exhausted = replace(solve_v2(self.ws, order), solver_level="L3", budget_exhausted=True,
                            optimality_proven=False)
        proof = recheck_v2(self.ws, order, None, exhausted, raise_on_fail=False)
        self.assertFalse(proof.passed)
        self.assertIn("预算", proof.detail)
        self.assertIsNone(proof.infeasibility_verified)
