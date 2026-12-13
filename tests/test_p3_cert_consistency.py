"""Phase 3 P0-1: Certificate field consistency, UNSAT root-cause substantiation, and proof scope."""

from __future__ import annotations

import unittest
from dataclasses import replace

from cases.benchmarks import load_scenario
from cases.benchmarks.verified_eda import load_eda_case
from harness.contracts import (
    CompatibilityFinding,
    LockConstraint,
    TargetSpec,
    UnsatCertificate,
)
from harness.io_utils import json_bytes, sha256_bytes
from harness.recheck import recheck_v2
from harness.solver import solve_v2
from tests.test_l3_budget import _build_l3_twisted_pair_fixture


def _order_sha(order) -> str:
    return sha256_bytes(json_bytes(order.to_dict()))


class CertificateFieldConsistencyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ws, self.order2, _ = load_eda_case("cases/case02_repin.json")
        self.res2 = solve_v2(self.ws, self.order2)
        self.sol2 = self.res2.primary_solution
        assert self.sol2 is not None
        self.cand2 = self.sol2.candidate

    def _assert_rejected(self, ws, order, result, candidate=None) -> str:
        proof = recheck_v2(ws, order, candidate, result, raise_on_fail=False)
        self.assertFalse(proof.passed, f"Expected rejection, got passed proof: {proof}")
        self.assertEqual(proof.proof_scope, "failed")
        return proof.detail

    def test_rejects_relabelled_cell_and_top_hazard_codes_and_messages(self) -> None:
        a_cell, b_cell = self.res2.matrix

        def relabel(hazard):
            return replace(
                hazard,
                findings=tuple(
                    replace(f, code="SIMULATED_UNRELATED", message="simulated unrelated")
                    for f in hazard.findings
                ),
            )

        self._assert_rejected(
            self.ws, self.order2,
            replace(self.res2, matrix=(a_cell, replace(b_cell, before_hazard=relabel(b_cell.before_hazard)))),
            self.cand2,
        )
        self._assert_rejected(
            self.ws, self.order2,
            replace(self.res2, before_hazards=tuple(relabel(h) for h in self.res2.before_hazards)),
            self.cand2,
        )
        # Swap a finding to a different valid code of the same severity.
        swapped = replace(
            b_cell.before_hazard,
            findings=tuple(
                replace(f, code="OUTPUT_TO_GND_SHORT") if f.severity == "S1" else f
                for f in b_cell.before_hazard.findings
            ),
        )
        self._assert_rejected(
            self.ws, self.order2,
            replace(self.res2, matrix=(a_cell, replace(b_cell, before_hazard=swapped))),
            self.cand2,
        )
        # Drop an S2 finding while keeping the S1 finding so max_severity stays identical.
        dropped_s2 = replace(
            b_cell.before_hazard,
            findings=tuple(f for f in b_cell.before_hazard.findings if f.severity == "S1"),
        )
        self._assert_rejected(
            self.ws, self.order2,
            replace(self.res2, matrix=(a_cell, replace(b_cell, before_hazard=dropped_s2))),
            self.cand2,
        )
        # Contradictory safe prose (Chinese and English) and arbitrary unrelated text on valid code.
        for bad_msg in ("无安全风险，完全兼容", "safe to plug directly, no risk", "completely unrelated ok", "hello world"):
            with self.subTest(bad_msg=bad_msg):
                tampered_msg = replace(
                    b_cell.before_hazard,
                    findings=tuple(replace(f, message=bad_msg) for f in b_cell.before_hazard.findings),
                )
                self._assert_rejected(
                    self.ws, self.order2,
                    replace(self.res2, matrix=(a_cell, replace(b_cell, before_hazard=tampered_msg))),
                    self.cand2,
                )
        # Fabricated cavity / conductor reference inside finding.
        bad_cav = replace(
            b_cell.before_hazard,
            findings=tuple(replace(f, cavity_ids=("99",)) for f in b_cell.before_hazard.findings),
        )
        self._assert_rejected(
            self.ws, self.order2,
            replace(self.res2, matrix=(a_cell, replace(b_cell, before_hazard=bad_cav))),
            self.cand2,
        )

    def test_rejects_tampered_board_claims_tier_cycle_and_secondary_solutions(self) -> None:
        tamper_cases = (
            ("switched_boards", dict(compatible_boards=("subB0",), incompatible_boards=("subB1",))),
            ("missing_incompat", dict(compatible_boards=("subB1",), incompatible_boards=())),
            ("dup_compat", dict(compatible_boards=("subB1", "subB1"), incompatible_boards=("subB0",))),
            ("wrong_tier_zero", dict(action_tier=0)),
            ("wrong_tier_dual", dict(action_tier=3)),
            ("wrong_cycle_high", dict(cycle_complexity=999)),
            ("wrong_cycle_zero", dict(cycle_complexity=0)),
        )
        for label, edits in tamper_cases:
            with self.subTest(case=label):
                sol = replace(self.sol2, **edits)
                self._assert_rejected(self.ws, self.order2, replace(self.res2, solutions=(sol,)), self.cand2)

        # Duplicate / broken secondary solution must be rejected.
        dup_sec = replace(self.res2, solutions=(self.sol2, replace(self.sol2, rank=2, moves=())))
        self._assert_rejected(self.ws, self.order2, dup_sec, self.cand2)
        exact_dup = replace(self.res2, solutions=(self.sol2, replace(self.sol2, rank=2)))
        self._assert_rejected(self.ws, self.order2, exact_dup, self.cand2)

    def test_rejects_relabelled_solver_level_and_y_branch_false_optimality(self) -> None:
        relabelled = replace(
            self.res2,
            solver_level="L2",
            solutions=(replace(self.sol2, dual_certificate=None),),
        )
        self._assert_rejected(self.ws, self.order2, relabelled, self.cand2)

        wy, oy = load_scenario("y_branch_dual_daughter")
        oy_host = replace(oy, movable_ends=frozenset({"A"}))
        ry = solve_v2(wy, oy_host)
        self.assertEqual(ry.verdict, "REPIN")
        self.assertFalse(ry.optimality_proven)
        proof_ok = recheck_v2(wy, oy_host, ry.primary_solution.candidate, ry)
        self.assertTrue(proof_ok.passed)
        self.assertTrue(proof_ok.feasibility_verified)
        self.assertIsNone(proof_ok.optimality_verified)
        self.assertEqual(proof_ok.proof_scope, "feasible_only")

        forged_y = replace(ry, optimality_proven=True)
        self._assert_rejected(wy, oy_host, forged_y, ry.primary_solution.candidate)


class UnsatRootCauseSubstantiationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ws, self.order3, _ = load_eda_case("cases/case03_unsat.json")
        self.res3 = solve_v2(self.ws, self.order3)
        _, self.order2, _ = load_eda_case("cases/case02_repin.json", self.ws)
        self.locked_order = replace(self.order2, locks=(LockConstraint("physical", end_id="B", cavities=("2",)),))
        self.res_locked = solve_v2(self.ws, self.locked_order)

    def test_rejects_unsubstantiated_unsat_root_causes_on_hard_physical_case(self) -> None:
        sha3 = _order_sha(self.order3)
        forged_certs = (
            ("empty_mechanical", UnsatCertificate("MECHANICAL", "SYNTHETIC-ONLY", diagnosed_harness_id="H01", order_sha256=sha3)),
            ("empty_soft_policy", UnsatCertificate("SOFT_POLICY", "SYNTHETIC-ONLY", diagnosed_harness_id="H01", order_sha256=sha3)),
            (
                "soft_policy_fake_mus",
                UnsatCertificate(
                    "SOFT_POLICY", "SYNTHETIC-ONLY",
                    minimal_unsat_constraints=("PROTECTED_SIGNAL:PWR",),
                    diagnosed_harness_id="H01", order_sha256=sha3,
                ),
            ),
            (
                "electrical_redline_fake_code",
                UnsatCertificate(
                    "ELECTRICAL_REDLINE", "SYNTHETIC-ONLY",
                    findings=(CompatibilityFinding("S1", "SIMULATED_UNRELATED", "fake"),),
                    diagnosed_harness_id="H01", order_sha256=sha3,
                ),
            ),
            (
                "electrical_redline_wrong_stage",
                UnsatCertificate(
                    "ELECTRICAL_REDLINE", "SYNTHETIC-ONLY",
                    findings=(CompatibilityFinding("S1", "CURRENT_CAPACITY_EXCEEDED", "fake"),),
                    diagnosed_harness_id="H01", order_sha256=sha3,
                ),
            ),
        )
        for label, cert in forged_certs:
            with self.subTest(case=label):
                proof = recheck_v2(
                    self.ws, self.order3, None, replace(self.res3, unsat_certificate=cert), raise_on_fail=False
                )
                self.assertFalse(proof.passed, f"{label} unexpectedly passed: {proof}")
                self.assertIsNone(proof.infeasibility_verified)
                self.assertEqual(proof.proof_scope, "failed")

    def test_rejects_empty_or_fabricated_soft_policy_mus(self) -> None:
        sha_l = _order_sha(self.locked_order)
        for label, cert in (
            ("empty_mus", UnsatCertificate("SOFT_POLICY", "SYNTHETIC-ONLY", diagnosed_harness_id="H01", order_sha256=sha_l)),
            (
                "nonexistent_lock",
                UnsatCertificate(
                    "SOFT_POLICY", "SYNTHETIC-ONLY",
                    minimal_unsat_constraints=("LOCK_PHYSICAL:B:99",),
                    diagnosed_harness_id="H01", order_sha256=sha_l,
                ),
            ),
            (
                "irrelevant_active_mus_pwr",
                UnsatCertificate(
                    "SOFT_POLICY", "SYNTHETIC-ONLY",
                    minimal_unsat_constraints=("PROTECTED_SIGNAL:PWR",),
                    diagnosed_harness_id="H01", order_sha256=sha_l,
                ),
            ),
            (
                "irrelevant_active_mus_pwr_gnd",
                UnsatCertificate(
                    "SOFT_POLICY", "SYNTHETIC-ONLY",
                    minimal_unsat_constraints=("PROTECTED_SIGNAL:PWR", "PROTECTED_SIGNAL:GND"),
                    diagnosed_harness_id="H01", order_sha256=sha_l,
                ),
            ),
            ("wrong_mechanical", UnsatCertificate("MECHANICAL", "SYNTHETIC-ONLY", diagnosed_harness_id="H01", order_sha256=sha_l)),
        ):
            with self.subTest(case=label):
                proof = recheck_v2(
                    self.ws, self.locked_order, None,
                    replace(self.res_locked, unsat_certificate=cert), raise_on_fail=False,
                )
                self.assertFalse(proof.passed, f"{label} unexpectedly passed: {proof}")
                self.assertEqual(proof.proof_scope, "failed")

    def test_rejects_electrical_redline_code_substitution_and_y_branch_second_end_hall(self) -> None:
        ws1, order1, _ = load_eda_case("cases/case01_reuse.json")

        def with_ma(board):
            c = board.get_connector("J1")
            ma = 1000 if board.board_id == "mainA" else 800
            first = replace(c.pins[0], electrical=replace(c.pins[0].electrical, current_ma=ma))
            return replace(board, connectors=(replace(c, pins=(first, *c.pins[1:])),))

        ws_ma = replace(ws1, boards=tuple(map(with_ma, ws1.boards)))
        h_part = ws_ma.connectors[0]
        ws_lim = replace(
            ws_ma,
            connectors=tuple(replace(h_part, rated_current_ma=100) if c == h_part else c for c in ws_ma.connectors),
        )
        res_elec = solve_v2(ws_lim, order1)
        self.assertEqual(res_elec.verdict, "UNSAT")
        self.assertEqual(res_elec.unsat_certificate.stage, "ELECTRICAL_REDLINE")
        self.assertTrue(recheck_v2(ws_lim, order1, None, res_elec).passed)

        # Substituting CURRENT_CAPACITY_EXCEEDED with an unrelated PWR_GND_SHORT must fail!
        forged_elec = replace(
            res_elec.unsat_certificate,
            findings=(CompatibilityFinding("S0", "PWR_GND_SHORT", "电源与地短路"),),
        )
        proof_bad = recheck_v2(
            ws_lim, order1, None, replace(res_elec, unsat_certificate=forged_elec), raise_on_fail=False
        )
        self.assertFalse(proof_bad.passed, f"Substituted electrical redline passed: {proof_bad}")
        self.assertEqual(proof_bad.proof_scope, "failed")

        # Multi-end Y-branch where second branch end C is hard-physically infeasible cannot claim SOFT_POLICY.
        wy, oy = load_scenario("y_branch_dual_daughter")
        act = wy.get_board("actuator_node_b")
        c_conn = act.get_connector("J1")
        nc_pins = tuple(
            replace(p, electrical=replace(p.electrical, protocol="NC", role="nc")) for p in c_conn.pins
        )
        wy_bad_c = replace(
            wy,
            boards=tuple(replace(act, connectors=(replace(c_conn, pins=nc_pins),)) if b == act else b for b in wy.boards),
        )
        oy_fixed = replace(oy, movable_ends=frozenset())
        ry_unsat = solve_v2(wy_bad_c, oy_fixed)
        self.assertEqual(ry_unsat.verdict, "UNSAT")
        forged_y_soft = UnsatCertificate(
            "SOFT_POLICY",
            "fake soft",
            minimal_unsat_constraints=("FIXED_END:B",),
            diagnosed_harness_id=ry_unsat.unsat_certificate.diagnosed_harness_id,
            order_sha256=_order_sha(oy_fixed),
        )
        proof_y_bad = recheck_v2(
            wy_bad_c, oy_fixed, None, replace(ry_unsat, unsat_certificate=forged_y_soft), raise_on_fail=False
        )
        self.assertFalse(proof_y_bad.passed, f"Y-branch second-end hard conflict accepted SOFT_POLICY: {proof_y_bad}")
        self.assertEqual(proof_y_bad.proof_scope, "failed")

    def test_y_branch_secondary_end_hall_distinct_and_same_board_disambiguation(self) -> None:
        wy, oy = load_scenario("y_branch_dual_daughter")
        # 1. Distinct boards on B1/B2: make actuator_node_b UART pins use UART1 (host B2 is UART2).
        act = wy.get_board("actuator_node_b")
        c_conn = act.get_connector("J1")
        uart1_pins = tuple(
            replace(p, electrical=replace(p.electrical, bus_group="UART1"))
            if p.electrical.protocol == "UART"
            else p
            for p in c_conn.pins
        )
        wy_dup_bus = replace(
            wy,
            boards=tuple(replace(act, connectors=(replace(c_conn, pins=uart1_pins),)) if b == act else b for b in wy.boards),
        )
        r_dist = solve_v2(wy_dup_bus, oy)
        self.assertEqual(r_dist.verdict, "UNSAT")
        self.assertEqual(r_dist.unsat_certificate.stage, "HARD_PHYSICAL")
        p_dist = recheck_v2(wy_dup_bus, oy, None, r_dist)
        self.assertTrue(p_dist.passed)
        self.assertTrue(p_dist.hall_verified)
        self.assertTrue(p_dist.infeasibility_verified)

        # 2. Same (board_id, connector_ref) on both B1 and B2: sensor_node_a.J1 (UART1) fails on B2.
        oy_same = replace(
            oy,
            targets=(
                TargetSpec("sensor_node_a", "J1", "B1", "required"),
                TargetSpec("sensor_node_a", "J1", "B2", "required"),
            ),
        )
        r_same = solve_v2(wy, oy_same)
        self.assertEqual(r_same.verdict, "UNSAT")
        self.assertEqual(r_same.unsat_certificate.stage, "HARD_PHYSICAL")
        self.assertEqual(r_same.unsat_certificate.minimal_conflict_boards, ("sensor_node_a.J1[B2]",))
        p_same = recheck_v2(wy, oy_same, None, r_same)
        self.assertTrue(p_same.passed)
        self.assertTrue(p_same.hall_verified)
        self.assertTrue(p_same.infeasibility_verified)

        # 3. Immovable Y-branch where both ends are hard-physical feasible emits true SOFT_POLICY MUS.
        oy_imm = replace(oy, movable_ends=frozenset())
        r_imm = solve_v2(wy, oy_imm)
        self.assertEqual(r_imm.verdict, "UNSAT")
        self.assertEqual(r_imm.unsat_certificate.stage, "SOFT_POLICY")
        self.assertEqual(r_imm.unsat_certificate.minimal_unsat_constraints, ("FIXED_END:B2",))
        self.assertTrue(recheck_v2(wy, oy_imm, None, r_imm).passed)

    def test_rejects_empty_mechanical_findings_when_mismatch_exists(self) -> None:
        stock = self.ws.inventory[0]
        wrong = replace(stock, ends=(stock.ends[0], replace(stock.ends[1], circuits=5)))
        ws = replace(self.ws, inventory=(wrong, *self.ws.inventory[1:]))
        res = solve_v2(ws, self.order2)
        self.assertEqual(res.verdict, "UNSAT")
        self.assertEqual(res.unsat_certificate.stage, "MECHANICAL")
        self.assertTrue(recheck_v2(ws, self.order2, None, res).passed)

        empty_mech = replace(res.unsat_certificate, findings=())
        proof = recheck_v2(ws, self.order2, None, replace(res, unsat_certificate=empty_mech), raise_on_fail=False)
        self.assertFalse(proof.passed)
        self.assertEqual(proof.proof_scope, "failed")


class ProofScopeAndOptimalityTests(unittest.TestCase):
    def test_l3_budget_erased_false_optimal_is_refuted_by_counterexample(self) -> None:
        ws, order = _build_l3_twisted_pair_fixture()
        limited = solve_v2(ws, order, l3_node_budget=51)
        self.assertEqual(limited.verdict, "REPIN")
        self.assertEqual(limited.primary_solution.total_cost, 1600)
        self.assertTrue(limited.budget_exhausted)
        self.assertFalse(limited.optimality_proven)

        # Honest budget-limited result passes feasibility only, never optimality certification.
        limited_proof = recheck_v2(ws, order, limited.primary_solution.candidate, limited)
        self.assertTrue(limited_proof.passed)
        self.assertTrue(limited_proof.feasibility_verified)
        self.assertIsNone(limited_proof.dual_verified)
        self.assertIsNone(limited_proof.optimality_verified)
        self.assertEqual(limited_proof.proof_scope, "feasible_only")

        # Erasing budget metadata and falsely claiming optimality must be refuted!
        forged_opt = replace(limited, optimality_proven=True, budget_exhausted=False, reason="")
        forged_proof = recheck_v2(ws, order, forged_opt.primary_solution.candidate, forged_opt, raise_on_fail=False)
        self.assertFalse(forged_proof.passed, f"Forged L3 optimality passed: {forged_proof}")
        self.assertIs(forged_proof.optimality_verified, False)
        self.assertEqual(forged_proof.proof_scope, "failed")
        self.assertIn("600", forged_proof.detail)

        # Full L3 solve (cost=600) passes feasibility but still has no independent DualCertificate.
        full = solve_v2(ws, order)
        self.assertEqual(full.primary_solution.total_cost, 600)
        self.assertTrue(full.optimality_proven)
        full_proof = recheck_v2(ws, order, full.primary_solution.candidate, full)
        self.assertTrue(full_proof.passed)
        self.assertTrue(full_proof.feasibility_verified)
        self.assertIsNone(full_proof.dual_verified)
        self.assertIsNone(full_proof.optimality_verified)
        self.assertEqual(full_proof.proof_scope, "feasible_only")

    def test_positive_proof_scopes_across_verdicts(self) -> None:
        ws, order1, _ = load_eda_case("cases/case01_reuse.json")
        res1 = solve_v2(ws, order1)
        p1 = recheck_v2(ws, order1, res1.primary_solution.candidate, res1)
        self.assertTrue(p1.passed)
        self.assertTrue(p1.feasibility_verified)
        self.assertTrue(p1.dual_verified)
        self.assertTrue(p1.optimality_verified)
        self.assertEqual(p1.proof_scope, "optimal_certified")

        _, order3, _ = load_eda_case("cases/case03_unsat.json", ws)
        res3 = solve_v2(ws, order3)
        p3 = recheck_v2(ws, order3, None, res3)
        self.assertTrue(p3.passed)
        self.assertIsNone(p3.feasibility_verified)
        self.assertIsNone(p3.optimality_verified)
        self.assertTrue(p3.infeasibility_verified)
        self.assertEqual(p3.proof_scope, "infeasibility_certified")

        ws_l3, order_l3 = _build_l3_twisted_pair_fixture(unsat_no_pair=True)
        res_diag = solve_v2(ws_l3, order_l3)
        p_diag = recheck_v2(ws_l3, order_l3, None, res_diag)
        self.assertTrue(p_diag.passed)
        self.assertIsNone(p_diag.infeasibility_verified)
        self.assertIsNone(p_diag.optimality_verified)
        self.assertEqual(p_diag.proof_scope, "diagnostic_only")

        ws_b, order_b = _build_l3_twisted_pair_fixture()
        res_nc = solve_v2(ws_b, order_b, l3_node_budget=2)
        p_nc = recheck_v2(ws_b, order_b, None, res_nc)
        self.assertTrue(p_nc.passed)
        self.assertIsNone(p_nc.feasibility_verified)
        self.assertIsNone(p_nc.optimality_verified)
        self.assertIsNone(p_nc.infeasibility_verified)
        self.assertEqual(p_nc.proof_scope, "confirmation_required")


if __name__ == "__main__":
    unittest.main()
