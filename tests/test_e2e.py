"""Full end-to-end integration tests for the unified CLI (`python -B -m harness`).

Exercises real `solve_v2`, independent `recheck_v2`, `compute_compat_matrix`,
`solve_fleet_cover`, `DialogSessionV2`, `ConnectorCatalog`, `load_workspace_manifest`,
`import_continuity_receipt`, and `export_review_bundle` across both real M1 JLCEDA
evidence and all 5 complex synthetic benchmark scenarios.
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from cases.benchmarks import list_scenarios
from harness.cli import EXIT_NEEDS_CONFIRMATION, EXIT_OK, EXIT_UNSAT, main
from harness.io_utils import atomic_write_json, sha256_bytes, strict_json_object


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
        rc = main(argv)
    return rc, stdout_buf.getvalue(), stderr_buf.getvalue()


class V2EndToEndCLITests(unittest.TestCase):
    """End-to-end verification of all 8 V2 CLI subcommands and cross-module contracts."""

    def test_m1_real_evidence_review_report_matrix_exit_codes(self) -> None:
        # 1. case01_reuse -> PASS (exit 0)
        rc1, out1, err1 = _run_cli(["review", "--case", "cases/case01_reuse.json", "--json"])
        self.assertEqual(rc1, EXIT_OK, err1)
        d1 = strict_json_object(out1, "case01")
        self.assertEqual(d1["verdict"], "PASS")
        self.assertEqual(d1["evidence_tier"], "eda_verified")
        self.assertTrue(d1["recheck_proof"]["passed"])
        self.assertTrue(d1["recheck_proof"]["dual_verified"])

        # 2. case02_repin -> REPIN (exit 0) + full atomic review bundle
        with tempfile.TemporaryDirectory() as tmp:
            rc2, out2, err2 = _run_cli(
                ["review", "--case", "cases/case02_repin.json", "--report-dir", tmp, "--json"]
            )
            self.assertEqual(rc2, EXIT_OK, err2)
            d2 = strict_json_object(out2, "case02")
            self.assertEqual(d2["verdict"], "REPIN")
            self.assertEqual(d2["solve_result"]["solutions"][0]["moved_terminals"], 2)
            self.assertTrue(d2["recheck_proof"]["passed"])
            bundle = d2["report_bundle"]
            self.assertIsNotNone(bundle)
            self.assertEqual(bundle["matrix_summary"]["regression_count"], 1)
            for fname, meta in bundle["files"].items():
                fpath = Path(tmp) / fname
                self.assertTrue(fpath.is_file(), f"Missing {fname}")
                self.assertEqual(sha256_bytes(fpath.read_bytes()), meta["sha256"])

        # 3. case03_unsat -> UNSAT (exit 3) + independent Hall witness certification
        rc3, out3, err3 = _run_cli(["review", "--case", "cases/case03_unsat.json", "--json"])
        self.assertEqual(rc3, EXIT_UNSAT, err3)
        d3 = strict_json_object(out3, "case03")
        self.assertEqual(d3["verdict"], "UNSAT")
        self.assertTrue(d3["recheck_proof"]["passed"])
        self.assertTrue(d3["recheck_proof"]["hall_verified"])

        # 4. Incomplete natural-language work order -> NEEDS_CONFIRMATION (exit 4)
        rc4, out4, err4 = _run_cli(["review", "--order", "我要兼容 subB1，用 H01", "--json"])
        self.assertEqual(rc4, EXIT_NEEDS_CONFIRMATION, err4)
        d4 = strict_json_object(out4, "incomplete-nl")
        self.assertEqual(d4["verdict"], "NEEDS_CONFIRMATION")
        self.assertFalse(d4["checklist"]["is_complete"])

        # 5. matrix subcommand on M1 with disk export
        with tempfile.TemporaryDirectory() as tmp:
            rc_m, out_m, err_m = _run_cli(["matrix", "--out-dir", tmp, "--json"])
            self.assertEqual(rc_m, EXIT_OK, err_m)
            dm = strict_json_object(out_m, "m1-matrix")
            self.assertGreaterEqual(dm["cell_count"], 4)
            self.assertTrue((Path(tmp) / "compat_matrix.md").is_file())
            self.assertTrue((Path(tmp) / "compat_matrix.csv").is_file())

        # 6. report subcommand supports --report-dir alias identically to --out-dir
        with tempfile.TemporaryDirectory() as tmp_alias:
            rc_ra, out_ra, err_ra = _run_cli(
                ["report", "--case", "cases/case02_repin.json", "--report-dir", tmp_alias, "--json"]
            )
            self.assertEqual(rc_ra, EXIT_OK, err_ra)
            dra = strict_json_object(out_ra, "report-alias")
            self.assertEqual(dra["verdict"], "REPIN")
            self.assertEqual(dra["evidence_tier"], "eda_verified")
            self.assertTrue(dra["recheck"]["passed"])
            self.assertTrue((Path(tmp_alias) / "wiring_viewer.html").is_file())
            self.assertTrue((Path(tmp_alias) / "audit_summary.json").is_file())

    def test_all_five_complex_scenarios_end_to_end_with_report_bundle(self) -> None:
        expected_expectations = {
            "industrial_16pin_mixed": ("REPIN", "H16_STD", 6, True),
            "y_branch_dual_daughter": ("REPIN", "H_Y_DUAL_01", 2, None),
            "both_end_weighted_repin": ("REPIN", "H8_STOCK_B", 2, None),
            "high_density_40pin_benchmark": ("REPIN", "H40_PARTIAL_37W", 5, True),
            "fleet_set_cover_matrix": ("PASS", "HF_01", 0, True),
        }
        self.assertEqual(set(list_scenarios()), set(expected_expectations.keys()))

        for scen_name, (exp_verdict, exp_harness, exp_moves, exp_dual) in expected_expectations.items():
            with self.subTest(scenario=scen_name), tempfile.TemporaryDirectory() as tmp:
                rc, out, err = _run_cli(["report", "--scenario", scen_name, "--out-dir", tmp, "--json"])
                self.assertEqual(rc, EXIT_OK, f"{scen_name} stderr: {err}")
                summary = strict_json_object(out, scen_name)
                self.assertEqual(summary["evidence_tier"], "synthetic_benchmark")
                self.assertEqual(summary["verdict"], exp_verdict)
                self.assertEqual(summary["primary_solution"]["harness_id"], exp_harness)
                self.assertEqual(summary["primary_solution"]["moved_terminals"], exp_moves)
                self.assertTrue(summary["recheck"]["passed"])
                if exp_dual is not None:
                    self.assertEqual(summary["recheck"]["dual_verified"], exp_dual)

                # Verify core deliverables exist and extras stay omitted by default
                actual_files = {p.name for p in Path(tmp).iterdir()}
                expected_files = {"audit_summary.json", "rework_sop.html", "wiring_viewer.html", "candidate.json"}
                if summary["matrix_summary"]["total_cells"] > 1:
                    expected_files.update({"compat_matrix.md", "compat_matrix.csv"})
                if summary["fleet_cover"] is not None:
                    expected_files.add("stock_recommendation.md")
                self.assertEqual(actual_files, expected_files, f"{scen_name}: unexpected bundle files {actual_files}")
                self.assertNotIn("rework_sop.md", actual_files)
                self.assertNotIn("continuity_receipt_template.json", actual_files)

                if scen_name == "fleet_set_cover_matrix":
                    self.assertIsNotNone(summary["fleet_cover"])
                    self.assertEqual(summary["fleet_cover"]["total_sku_count"], 4)
                    self.assertGreater(summary["fleet_cover"]["s0_mismating_count"], 0)

    def test_fleet_cli_default_and_avoid_s0_mismating(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_md = Path(tmp) / "fleet.md"
            rc, out, err = _run_cli(
                ["fleet", "--scenario", "fleet_set_cover_matrix", "--out", str(out_md), "--json"]
            )
            self.assertEqual(rc, EXIT_OK, err)
            data = strict_json_object(out, "fleet-default")
            self.assertTrue(data["fleet_cover"]["feasible"])
            self.assertEqual(data["fleet_cover"]["total_sku_count"], 4)
            self.assertGreater(len(data["fleet_cover"]["s0_mismating_pairs"]), 0)
            self.assertTrue(out_md.is_file())

            # With --avoid-s0-mismating on shared XHP-6 keying across 5V/12V reversed rails -> infeasible (exit 3)
            rc_safe, out_safe, err_safe = _run_cli(
                ["fleet", "--scenario", "fleet_set_cover_matrix", "--avoid-s0-mismating", "--json"]
            )
            self.assertEqual(rc_safe, EXIT_UNSAT, err_safe)
            d_safe = strict_json_object(out_safe, "fleet-safe")
            self.assertFalse(d_safe["fleet_cover"]["feasible"])

    def test_dialog_full_lifecycle_start_resume_whatif_confirm_replay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            orders_root = Path(tmp) / "orders"
            report_dir = Path(tmp) / "report_bundle"

            # 1. dialog start (incomplete: missing movable_ends -> exit 4)
            rc1, out1, err1 = _run_cli(
                [
                    "dialog",
                    "start",
                    "--orders-root",
                    str(orders_root),
                    "--order-id",
                    "E2E-DLG-01",
                    "--text",
                    "只需连接子板 subB1，用 H01",
                    "--json",
                ]
            )
            self.assertEqual(rc1, EXIT_NEEDS_CONFIRMATION, err1)
            r1 = strict_json_object(out1, "dlg-start")["record"]
            self.assertEqual(r1["revision_id"], "r001")
            self.assertIsNone(r1["confirmation_digest"])

            # 2. dialog resume (hybrid: natural language --reply + structured --patch)
            rc2, out2, err2 = _run_cli(
                [
                    "dialog",
                    "resume",
                    "--orders-root",
                    str(orders_root),
                    "--order-id",
                    "E2E-DLG-01",
                    "--from",
                    "r001",
                    "--reply",
                    "只准动 B 端",
                    "--patch",
                    '{"op":"set","field":"max_moved","value":2}',
                    "--json",
                ]
            )
            self.assertEqual(rc2, EXIT_NEEDS_CONFIRMATION, err2)
            r2 = strict_json_object(out2, "dlg-resume")["record"]
            self.assertEqual(r2["revision_id"], "r002")
            self.assertEqual(r2["input_mode"], "hybrid")
            digest = r2["confirmation_digest"]
            self.assertIsNotNone(digest)

            # 3. dialog whatif (real solve_v2 + recheck_v2 injected)
            rc3, out3, err3 = _run_cli(
                [
                    "dialog",
                    "whatif",
                    "--orders-root",
                    str(orders_root),
                    "--order-id",
                    "E2E-DLG-01",
                    "--from",
                    "r002",
                    "--scenario-patch",
                    'use_h02={"op":"set","field":"candidate_harnesses","value":["H02"]}',
                    "--scenario-patch",
                    'lock_b2={"op":"add","field":"locks","value":{"kind":"physical","end_id":"B","cavities":["2"]}}',
                    "--json",
                ]
            )
            self.assertEqual(rc3, EXIT_OK, err3)
            wi = strict_json_object(out3, "dlg-whatif")
            self.assertEqual(wi["base_outcome"]["verdict"], "REPIN")
            self.assertEqual(wi["base_outcome"]["moved_terminals"], 2)
            self.assertTrue(wi["base_outcome"]["recheck_passed"])
            by_name = {s["name"]: s for s in wi["scenarios"]}
            self.assertEqual(by_name["use_h02"]["outcome"]["verdict"], "PASS")
            self.assertEqual(by_name["use_h02"]["delta_moves"], -2)
            self.assertEqual(by_name["lock_b2"]["outcome"]["verdict"], "UNSAT")

            # 4. dialog confirm via --approve-digest + report bundle export
            rc4, out4, err4 = _run_cli(
                [
                    "dialog",
                    "confirm",
                    "--orders-root",
                    str(orders_root),
                    "--order-id",
                    "E2E-DLG-01",
                    "--from",
                    "r002",
                    "--approve-digest",
                    digest,
                    "--report-dir",
                    str(report_dir),
                    "--json",
                ]
            )
            self.assertEqual(rc4, EXIT_OK, err4)
            c4 = strict_json_object(out4, "dlg-confirm")
            self.assertEqual(c4["record"]["revision_id"], "r003")
            self.assertEqual(c4["record"]["verdict"], "REPIN")
            self.assertTrue(c4["record"]["recheck_proof"]["passed"])
            self.assertTrue((report_dir / "wiring_viewer.html").is_file())
            self.assertTrue((Path(c4["revision_dir"]) / "candidate.json").is_file())

            # 5. dialog replay verifies hash chain + semantics + deterministic solve parity
            rc5, out5, err5 = _run_cli(
                [
                    "dialog",
                    "replay",
                    "--orders-root",
                    str(orders_root),
                    c4["revision_dir"],
                    "--json",
                ]
            )
            self.assertEqual(rc5, EXIT_OK, err5)
            rep5 = strict_json_object(out5, "dlg-replay")
            self.assertTrue(rep5["verified"])
            self.assertEqual(rep5["record"]["verdict"], "REPIN")

    def test_catalog_and_workspace_subcommands_including_continuity_upgrade(self) -> None:
        # 1. catalog list / show / check-mating / view
        rc_l, out_l, err_l = _run_cli(["catalog", "list", "--series", "XH", "--json"])
        self.assertEqual(rc_l, EXIT_OK, err_l)
        dl = strict_json_object(out_l, "cat-list")
        self.assertGreaterEqual(dl["count"], 4)

        rc_s, out_s, err_s = _run_cli(["catalog", "show", "B4B-XH-A", "--json"])
        self.assertEqual(rc_s, EXIT_OK, err_s)
        ds = strict_json_object(out_s, "cat-show")
        self.assertEqual(ds["part_number"], "B4B-XH-A")
        self.assertEqual(ds["circuits"], 4)

        rc_m1, out_m1, _ = _run_cli(["catalog", "check-mating", "B4B-XH-A", "XHP-4", "--json"])
        self.assertEqual(rc_m1, EXIT_OK)
        self.assertTrue(strict_json_object(out_m1, "mate-ok")["compatible"])

        rc_m2, out_m2, _ = _run_cli(["catalog", "check-mating", "B4B-XH-A", "PHR-8", "--json"])
        self.assertEqual(rc_m2, EXIT_UNSAT)
        self.assertFalse(strict_json_object(out_m2, "mate-bad")["compatible"])

        rc_v, out_v, err_v = _run_cli(
            [
                "catalog",
                "view",
                "B4B-XH-A",
                "--face",
                "mounting_surface",
                "--key",
                "boss_right",
                "--pos",
                "1",
                "--json",
            ]
        )
        self.assertEqual(rc_v, EXIT_OK, err_v)
        dv = strict_json_object(out_v, "cat-view")
        self.assertTrue(dv["resolved"])
        self.assertEqual(dv["cavity_id"], "4")

        # 2. workspace scenarios
        rc_sc, out_sc, err_sc = _run_cli(["workspace", "scenarios", "--json"])
        self.assertEqual(rc_sc, EXIT_OK, err_sc)
        dsc = strict_json_object(out_sc, "ws-scenarios")
        self.assertEqual(len(dsc["scenarios"]), 5)
        self.assertTrue(all(s["evidence_tier"] == "synthetic_benchmark" for s in dsc["scenarios"]))

        # 3. workspace import-continuity round-trip from template embedded in rework_sop.html
        with tempfile.TemporaryDirectory() as tmp:
            rep_dir = Path(tmp) / "rep"
            rc_r, _, err_r = _run_cli(["report", "--case", "cases/case01_reuse.json", "--out-dir", str(rep_dir), "--json"])
            self.assertEqual(rc_r, EXIT_OK, err_r)
            self.assertFalse((rep_dir / "continuity_receipt_template.json").exists())
            sop_html = (rep_dir / "rework_sop.html").read_text(encoding="utf-8")
            tpl_match = re.search(
                r'<script[^>]*id="continuity-receipt-template"[^>]*>(.*?)</script>',
                sop_html,
                re.DOTALL,
            )
            self.assertIsNotNone(tpl_match)
            tpl = strict_json_object(tpl_match.group(1), "tpl")
            tpl["measured_at"] = "2026-12-05T20:42:00Z"
            tpl["operator"] = "qa-engineer"
            tpl["instrument"] = "Fluke-87V"
            for pair in tpl["pairs"]:
                pair["passed"] = True
                pair["resistance_mohm"] = 85
            filled_path = Path(tmp) / "filled_receipt.json"
            atomic_write_json(filled_path, tpl)

            ws_out = Path(tmp) / "upgraded_workspace.json"
            rc_imp, out_imp, err_imp = _run_cli(
                ["workspace", "import-continuity", str(filled_path), "--out", str(ws_out), "--json"]
            )
            self.assertEqual(rc_imp, EXIT_OK, err_imp)
            dimp = strict_json_object(out_imp, "ws-import")
            self.assertTrue(dimp["imported"])
            self.assertTrue(dimp["all_passed"])
            self.assertEqual(dimp["continuity_status"], "measured")
            self.assertTrue(ws_out.is_file())

        # 4. workspace verify (table-only manifest + CAS cache miss -> hit)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pin_csv = root / "host_pins.csv"
            pin_csv.write_text(
                "connector_ref,cavity_id,pad_id,net_name,bus_group,protocol,role,voltage_nom_mv,signal_name,direction,device_pin\n"
                "J1,1,1,3V3,PWR_3V3,PWR,source,3300,PWR,pwr,U1.1\n"
                "J1,2,2,TX,UART0,UART,tx,3300,TX,out,U1.2\n"
                "J1,3,3,RX,UART0,UART,rx,3300,RX,in,U1.3\n"
                "J1,4,4,GND,GND_SYS,GND,gnd,0,GND,gnd,U1.4\n",
                encoding="utf-8",
            )
            h_json = root / "H_TEST.json"
            atomic_write_json(
                h_json,
                {
                    "schema": "harness-inventory/2",
                    "harness_id": "H_TEST",
                    "ends": [
                        {"end_id": "A", "housing_part": "XHP-4", "keying_code": "XH-4", "connector_ref": "J1", "circuits": 4},
                        {"end_id": "B", "housing_part": "XHP-4", "keying_code": "XH-4", "connector_ref": "J1", "circuits": 4},
                    ],
                    "conductors": [
                        {"conductor_id": f"W{i}", "terminals": [{"end_id": "A", "cavity_id": str(i)}, {"end_id": "B", "cavity_id": str(i)}]}
                        for i in range(1, 5)
                    ],
                },
            )
            manifest_path = root / "workspace.json"
            atomic_write_json(
                manifest_path,
                {
                    "schema": "harness-workspace/2",
                    "boards": [
                        {
                            "board_id": "tbl_host",
                            "family": "tbl",
                            "revision": "r1",
                            "role": "host",
                            "adapter": "table-only",
                            "source": "host_pins.csv",
                            "connector_parts": {"J1": "B4B-XH-A"},
                        }
                    ],
                    "harnesses": ["H_TEST.json"],
                    "policy": {"protected_signals": ["PWR", "GND"]},
                },
            )
            cache_dir = root / "cas_cache"
            rc_v1, out_v1, err_v1 = _run_cli(
                ["workspace", "verify", str(manifest_path), "--cache-dir", str(cache_dir), "--json"]
            )
            self.assertEqual(rc_v1, EXIT_OK, err_v1)
            dv1 = strict_json_object(out_v1, "ws-verify-1")
            self.assertTrue(dv1["verified"])
            self.assertEqual(dv1["evidence_tier"], "table_only")
            self.assertEqual(dv1["cache_misses"], ["tbl_host"])

            rc_v2, out_v2, err_v2 = _run_cli(
                ["workspace", "verify", str(manifest_path), "--cache-dir", str(cache_dir), "--json"]
            )
            self.assertEqual(rc_v2, EXIT_OK, err_v2)
            dv2 = strict_json_object(out_v2, "ws-verify-2")
            self.assertEqual(dv2["cache_hits"], ["tbl_host"])

    def test_benchmark_subprocess_passes_all_eight_cases(self) -> None:
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "harness", "benchmark", "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(proc.returncode, EXIT_OK, proc.stderr)
        data = strict_json_object(proc.stdout, "benchmark-subprocess")
        self.assertTrue(data["all_passed"])
        self.assertEqual(data["count"], 8)
        for item in data["results"]:
            self.assertTrue(item["ok"], f"Benchmark failed on {item['name']}: {item}")
            self.assertTrue(item["recheck_passed"])


if __name__ == "__main__":
    unittest.main()
