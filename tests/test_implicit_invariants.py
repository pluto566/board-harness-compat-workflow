"""Pure-stdlib unittest suite verifying proven implicit invariants of harness/.

Covers the deterministic stdlib-verifiable invariants proved in
``tools/invariants/proof_exact_algos.py`` and
``tools/invariants/proof_catalog_evidence.py``, plus regression guards that the
known counterexamples in ``tools/invariants/counterexamples.py`` remain
reproducible against unmodified ``harness/``.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
_INV_DIR = _REPO_ROOT / "tools" / "invariants"
if str(_INV_DIR) not in sys.path:
    sys.path.insert(0, str(_INV_DIR))

import counterexamples
import proof_catalog_evidence
import proof_exact_algos


class TestExactAlgorithmInvariants(unittest.TestCase):
    """INV-01..INV-06 exact exhaustive algorithm invariants."""

    def test_inv01_inv02_inv03_matching_and_murty_exhaustive(self) -> None:
        outcomes = proof_exact_algos.verify_matching_and_murty_exhaustive()
        self.assertEqual([o.inv_id for o in outcomes], ["INV-01", "INV-02", "INV-03"])
        for o in outcomes:
            with self.subTest(inv_id=o.inv_id):
                self.assertTrue(o.ok, o.summary)

    def test_inv04_mcmf_exhaustive(self) -> None:
        outcome = proof_exact_algos.verify_mcmf_exhaustive()
        self.assertEqual(outcome.inv_id, "INV-04")
        self.assertTrue(outcome.ok, outcome.summary)

    def test_inv05_set_cover_exhaustive(self) -> None:
        outcome = proof_exact_algos.verify_set_cover_exhaustive()
        self.assertEqual(outcome.inv_id, "INV-05")
        self.assertTrue(outcome.ok, outcome.summary)

    def test_inv06_quickxplain_all_monotone_n4(self) -> None:
        outcome = proof_exact_algos.verify_quickxplain_all_monotone_n4()
        self.assertEqual(outcome.inv_id, "INV-06")
        self.assertTrue(outcome.ok, outcome.summary)


class TestCatalogAndEvidenceInvariants(unittest.TestCase):
    """INV-07, INV-09, INV-10, INV-22, INV-27, INV-29, INV-30 runtime invariants."""

    def test_inv07_and_inv09_move_cost_and_d4_runtime(self) -> None:
        outcomes = proof_catalog_evidence.verify_inv07_and_inv09_runtime()
        self.assertEqual([o.inv_id for o in outcomes], ["INV-07", "INV-09"])
        for o in outcomes:
            with self.subTest(inv_id=o.inv_id):
                self.assertTrue(o.ok, o.summary)

    def test_inv10_builtin_views_exhaustive(self) -> None:
        outcome = proof_catalog_evidence.verify_inv10_builtin_views_exhaustive()
        self.assertEqual(outcome.inv_id, "INV-10")
        self.assertTrue(outcome.ok, outcome.summary)

    def test_inv22_electrical_core_parity(self) -> None:
        outcome = proof_catalog_evidence.verify_inv22_electrical_core_parity()
        self.assertEqual(outcome.inv_id, "INV-22")
        self.assertTrue(outcome.ok, outcome.summary)

    def test_inv27_isolation_and_tamper_resistance(self) -> None:
        outcome = proof_catalog_evidence.verify_inv27_isolation_and_tamper_resistance()
        self.assertEqual(outcome.inv_id, "INV-27")
        self.assertTrue(outcome.ok, outcome.summary)

    def test_inv29_and_inv30_runtime(self) -> None:
        outcomes = proof_catalog_evidence.verify_inv29_and_inv30_runtime()
        self.assertEqual([o.inv_id for o in outcomes], ["INV-29", "INV-30"])
        for o in outcomes:
            with self.subTest(inv_id=o.inv_id):
                self.assertTrue(o.ok, o.summary)


class TestCounterexampleReproducers(unittest.TestCase):
    """All 11 documented counterexamples reproduce cleanly on unmodified harness/."""

    def test_all_counterexamples_reproduce(self) -> None:
        outcomes = counterexamples.run_all()
        self.assertEqual(len(outcomes), 11)
        for o in outcomes:
            with self.subTest(inv_id=o.inv_id):
                self.assertEqual(o.kind, "COUNTEREXAMPLE")
                self.assertTrue(o.ok, o.summary)


if __name__ == "__main__":
    unittest.main()
