"""Integrity checks for the files handed off from review to bench import."""
import hashlib
import json
import re
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from cases.benchmarks.verified_eda import load_eda_case
from harness.cli.common import solve_and_recheck
from harness.evidence import validate_safe_output_dir
from harness.io_utils import ConfirmationRequiredV2
from harness.reporting import export_review_bundle
from harness.reporting.stock_report import build_stock_ranking, render_stock_recommendation_md
from tests.test_l3_budget import _build_l3_twisted_pair_fixture
from tests.test_u2_diff_epro2 import _run_cli_inproc


class DeliveryIntegrityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bundle = self.root / "report"
        self.case = "cases/case02_repin.json"

    def run_cli(self, *args):
        rc, out, err = _run_cli_inproc([str(x) for x in args] + ["--json"])
        self.assertTrue(out, err)
        return rc, json.loads(out)

    def test_reuse_identical_or_reject_before_any_write(self):
        args = ["report", "--case", self.case, "--out-dir", self.bundle]
        rc, summary = self.run_cli(*args)
        self.assertEqual(rc, 0, summary)
        self.assertEqual(self.run_cli(*args)[0], 0)
        files = {p.name: p.read_bytes() for p in self.bundle.iterdir()}
        self.assertEqual(set(files), set(summary["files"]) | {"audit_summary.json"})
        digest = hashlib.sha256(files["candidate.json"]).hexdigest()
        self.assertEqual(summary["files"]["candidate.json"]["sha256"], digest)
        self.assertEqual(summary["recheck"]["candidate_sha256"], digest)
        args[2] = "cases/case03_unsat.json"
        self.assertEqual(self.run_cli(*args)[0], 2)
        self.assertEqual(files, {p.name: p.read_bytes() for p in self.bundle.iterdir()})
        args[-1] = self.root / "unsat"
        self.assertEqual(self.run_cli(*args)[0], 3)
        self.assertFalse((args[-1] / "candidate.json").exists())

    def test_review_and_custom_path_are_independent(self):
        custom = self.root / "other" / "wire.json"
        rc, _ = self.run_cli("review", "--case", self.case, "--report-dir", self.bundle, "--candidate-out", custom)
        self.assertEqual(rc, 0)
        self.assertEqual(custom.read_bytes(), (self.bundle / "candidate.json").read_bytes())
        self.assertEqual(list(custom.parent.iterdir()), [custom])

    def test_reject_unrelated_proof(self):
        ws, order, _ = load_eda_case(self.case)
        result, proof = solve_and_recheck(ws, order)
        with self.assertRaises(ValueError):
            export_review_bundle(self.bundle, ws, order, result, replace(proof, candidate_sha256="0"*64))
        self.assertFalse(self.bundle.exists())

    def test_unproven_and_unavailable(self):
        ws, order, _ = load_eda_case(self.case)
        ws = replace(ws, inventory=tuple(replace(h, stock_qty=0) for h in ws.inventory))
        result, proof = solve_and_recheck(ws, order)
        result = replace(result, optimality_proven=False, budget_exhausted=True)
        item = build_stock_ranking(ws, order, result, proof)[0]
        self.assertFalse(item["stock_available"])
        self.assertNotIn("首选最优方案", item["note"])
        self.assertIn("缺货", item["note"])

    def test_evidence_is_read_only(self):
        with self.assertRaises(ConfirmationRequiredV2):
            validate_safe_output_dir("evidence/boards")

    def test_solver_flag_cannot_replace_a_checked_certificate(self):
        ws, order = _build_l3_twisted_pair_fixture()
        short, proof = solve_and_recheck(ws, order, l3_node_budget=51)
        full, full_proof = solve_and_recheck(ws, order)
        self.assertEqual((short.primary_solution.total_cost, full.primary_solution.total_cost), (1600, 600))
        forged = replace(short, optimality_proven=True, budget_exhausted=False, reason="")
        for result, checked in ((forged, proof), (full, full_proof)):
            with self.subTest(cost=result.primary_solution.total_cost):
                self.assertTrue(checked.passed)
                self.assertIsNone(checked.dual_verified)
                md = render_stock_recommendation_md(ws, order, result, checked)
                self.assertNotIn("首选最优方案", md)
                self.assertNotIn("最优性证明 True", md)
                self.assertIn("未独立验证全局最优性", md)
        self.assertIn("未证明最优", build_stock_ranking(ws, order, short, proof)[0]["note"])

    def test_stock_reports_only_the_matching_certificate_it_checked(self):
        ws, order, _ = load_eda_case(self.case)
        result, proof = solve_and_recheck(ws, order)
        self.assertTrue(proof.dual_verified)
        self.assertIn("匹配对偶证书已核验", build_stock_ranking(ws, order, result, proof)[0]["note"])
        no_cert = replace(result.primary_solution, dual_certificate=None)
        relabelled = replace(result, solver_level="L2", solutions=(no_cert,))
        self.assertNotIn("证书已核验", build_stock_ranking(ws, order, relabelled, proof)[0]["note"])

    def test_replay_recomputes_receipt_on_reviewed_candidate(self):
        self.assertEqual(self.run_cli("report", "--case", self.case, "--out-dir", self.bundle)[0], 0)
        sop_html = (self.bundle / "rework_sop.html").read_text(encoding="utf8")
        m = re.search(r'<script[^>]*id="continuity-receipt-template"[^>]*>(.*?)</script>', sop_html, re.DOTALL)
        self.assertIsNotNone(m)
        template = json.loads(m.group(1))
        template.update(operator="SIM", instrument="SIM", measured_at="2026-12-12T01:02:03Z",
                        measurement_id="SIM-1", all_passed=False, short_faults=["SIM short"])
        for pair in template["pairs"]:
            pair.update(resistance_mohm=115, passed=True)
        receipt, record = self.root / "receipt.json", self.root / "record.json"
        receipt.write_text(json.dumps(template), encoding="utf8")
        cmd = ["workspace", "import-continuity", receipt, "--candidate", self.bundle / "candidate.json"]
        self.assertEqual(self.run_cli(*cmd, "--case", self.case, "--out", record)[0], 3)
        self.assertEqual(self.run_cli(*cmd, "--case", "cases/case01_reuse.json")[0], 4)
        saved = json.loads(record.read_bytes())
        saved.update(continuity_status="measured", all_passed=True)
        record.write_text(json.dumps(saved), encoding="utf8")
        args = ["review", "--case", self.case, "--continuity-record", record]
        rc, result = self.run_cli(*args)
        self.assertEqual(rc, 0)
        self.assertEqual(result["before_continuity_status"], "unmeasured")
        self.assertEqual(result["after_continuity_status"], "failed")
        self.assertIn("continuity=failed", result["summary_markdown"])
        saved["receipt"]["short_faults"] = []
        record.write_text(json.dumps(saved), encoding="utf8")
        self.assertEqual(self.run_cli(*args)[0], 4)
