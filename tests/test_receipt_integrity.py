"""Round-trip regression tests with simulated readings only."""

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from cases.benchmarks.verified_eda import load_eda_case
from harness.cli.common import solve_and_recheck
from harness.evidence import apply_candidate_to_workspace, import_continuity_receipt
from harness.io_utils import ConfirmationRequiredV2
from harness.mcp_tools import dispatch_tool
from harness.reporting import build_continuity_receipt_template, export_review_bundle


class ReceiptIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.ws, self.order, _ = load_eda_case("cases/case02_repin.json")
        self.res, self.proof = solve_and_recheck(self.ws, self.order)
        self.cand = self.res.primary_solution.candidate
        self.data = build_continuity_receipt_template(self.ws, self.order, self.res)
        self.data.update(operator="SIM", instrument="SIM", measured_at="2026-12-12T00:00:00Z",
                         measurement_id="sim", all_passed=True)
        self.data["pairs"] = [dict(p, passed=True, resistance_mohm=100) for p in self.data["pairs"]]

    def imported(self, **changes):
        return import_continuity_receipt(self.ws, {**self.data, **changes}, candidate=self.cand)

    def test_manual_faults_and_disagreement(self):
        for changes in ({"open_faults": ["open"]}, {"short_faults": ["short"]}, {"all_passed": False}):
            with self.subTest(changes=changes):
                updated = self.imported(**changes)
                self.assertEqual(updated.get_harness("H01").continuity_tier, "failed")
                self.assertFalse(updated.continuity_measurements[-1].all_passed)
        for changes in ({"open_faults": "open"}, {"short_faults": [None]}, {"all_passed": "true"}):
            with self.assertRaises(ConfirmationRequiredV2):
                self.imported(**changes)

    def test_no_qualitative_or_unbound_upgrade(self):
        for receipt in (dict(self.data, pairs=[dict(p, resistance_mohm=None) for p in self.data["pairs"]]),
                        {k: v for k, v in self.data.items() if k not in ("snapshot_id", "topology_sha256")}):
            result = import_continuity_receipt(self.ws, receipt, candidate=self.cand)
            self.assertFalse(result.continuity_measurements[-1].all_passed)
            self.assertNotEqual(result.get_harness("H01").continuity_tier, "measured")

    def test_identity_and_candidate_data(self):
        for changes in ({"order_id": "other"}, {"snapshot_id": "0" * 64}):
            with self.assertRaises(ConfirmationRequiredV2):
                self.imported(**changes)
        self.assertNotEqual(self.imported(topology_sha256="0"*64).get_harness("H01").continuity_tier, "measured")
        cand = self.cand.to_dict()
        cond = cand["topology"]["conductors"][0]
        cond["max_cavity_span"] = 1
        self.assertEqual(apply_candidate_to_workspace(self.ws, cand).get_harness("H01").conductors[0].max_cavity_span, 1)
        cond["terminals"][0]["parked"] = "false"
        with self.assertRaises(ConfirmationRequiredV2):
            apply_candidate_to_workspace(self.ws, cand)

    def test_failed_needs_full_retest(self):
        bad = self.imported(pairs=[dict(self.data["pairs"][0], passed=False)])
        partial = import_continuity_receipt(bad, dict(self.data, pairs=self.data["pairs"][1:]), candidate=self.cand)
        self.assertEqual(partial.get_harness("H01").continuity_tier, "failed")
        good = import_continuity_receipt(partial, dict(self.data, measurement_id="retest"), candidate=self.cand)
        self.assertEqual(good.get_harness("H01").continuity_tier, "measured")
        self.assertEqual(len(good.continuity_measurements), 3)
        short = self.imported(short_faults=["manual"])
        self.assertEqual(import_continuity_receipt(short, self.data).get_harness("H01").continuity_tier, "failed")

    def test_repin_must_not_reuse_before_readings(self):
        _, reuse, _ = load_eda_case("cases/case01_reuse.json")
        template = build_continuity_receipt_template(self.ws, reuse, solve_and_recheck(self.ws, reuse)[0])
        data = {**self.data, **template, "operator": "SIM", "instrument": "SIM", "all_passed": True,
                "measured_at": "2026-12-12T00:00:00Z",
                "pairs": [dict(p, passed=True, resistance_mohm=100) for p in template["pairs"]]}
        updated = import_continuity_receipt(self.ws, data)
        res, proof = solve_and_recheck(updated, self.order)
        with tempfile.TemporaryDirectory() as tmp:
            summary = export_review_bundle(tmp, updated, self.order, res, proof)
            self.assertEqual(summary["before_continuity_status"], "measured")
            self.assertEqual(summary["after_continuity_status"], "unmeasured")
            self.assertEqual(summary["after_continuity_coverage"]["verified"], 0)
            self.assertIn('data-continuity-status="unmeasured"', (Path(tmp)/"rework_sop.html").read_text(encoding="utf8"))
            self.assertIn("continuity: unmeasured", (Path(tmp)/"wiring_viewer.html").read_text(encoding="utf8"))

    def test_mcp_receipt_checks_the_explicit_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate, receipt = Path(tmp)/"candidate.json", Path(tmp)/"receipt.json"
            candidate.write_text(json.dumps(self.cand.to_dict()), encoding="utf8")
            receipt.write_text(json.dumps(self.data), encoding="utf8")
            args = {"receipt_path": str(receipt), "candidate_path": str(candidate)}
            result, err = dispatch_tool("import_continuity", {**args, "case_path": "cases/case02_repin.json"})
            self.assertFalse(err, result)
            self.assertEqual(result["continuity_status"], "measured")
            for spec in ({"case_path": "cases/case01_reuse.json"}, {"order_text": "用 H01 接 B1。只动 B 端。"}):
                with self.subTest(spec=spec):
                    result, err = dispatch_tool("import_continuity", {**args, **spec})
                    self.assertTrue(err, result)
                    self.assertEqual(result["error_code"], "ORDER_MISMATCH")

    def test_mcp_rechecks_the_same_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            candidate, receipt = root/"candidate.json", root/"receipt.json"
            candidate.write_text(json.dumps(self.cand.to_dict()), encoding="utf8")
            args = {"receipt_path": str(receipt), "candidate_path": str(candidate)}
            receipt.write_text(json.dumps(dict(self.data, short_faults=["manual"])), encoding="utf8")
            result, err = dispatch_tool("import_continuity", args)
            self.assertFalse(err, result)
            self.assertEqual(result["short_faults"], ["manual"])
            self.assertFalse(result["all_passed"])
            receipt.write_text(json.dumps(dict(self.data, order_id="other")), encoding="utf8")
            self.assertTrue(dispatch_tool("import_continuity", args)[1])
